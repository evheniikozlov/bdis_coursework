"""Контролер швидкості генератора (token bucket за цільовим часом).

Швидкість зберігається в Redis (config:generator_speed) — UI змінює її
через API. Завантажувач перечитує значення не рідше ніж раз на 0.5 с
(а роутер ще й передає нове значення напряму через set_local), тож зміна
слайдера діє менш ніж за секунду навіть на швидкості 10 записів/с.

Розмір батчу = speed/10 (1..500): ~10 батчів за секунду на будь-якій
швидкості — плавний потік, а 5000 записів/с досяжні батчами по 500.
Обмеження швидкості: кожен батч "купує" n/speed секунд; спимо до
наступного запланованого моменту. Якщо відстаємо більше ніж на 1 с
(повільна БД) — графік скидається, без "наздоганяючих" сплесків.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

from app.config import settings

log = logging.getLogger("app.loader.speed")

REFRESH_SEC = 0.5
# 4 батчі/с: менше fsync-ів на документ (диск ноутбука — QLC NVMe без DRAM, fsync дорогий),
# при цьому графік швидкості на UI лишається плавним (вікно 1 с)
BATCHES_PER_SEC = 4
MAX_BATCH = 500

# Backpressure (AIMD, як керування вікном у TCP): генератор отримує відгук від запису —
# медіану часу циклу батчу (запис у MongoDB + очікування ES/Neo4j попереднього батчу) за
# останні BP_WINDOW батчів. Довше за BP_SLO_MS — сховища не встигають: дозволена швидкість
# множиться на BP_DECREASE (не частіше разу на BP_STEP_SEC); швидше — плавно росте на
# BP_INCREASE_FRAC від цільової до значення слайдера. Розмір батчу йде за дозволеною
# швидкістю, тож затримка запису повертається в межі SLO.
BP_SLO_MS = 600.0
BP_WINDOW = 8
BP_DECREASE = 0.7
BP_INCREASE_FRAC = 0.05
BP_STEP_SEC = 1.0


def clamp_speed(speed: int | float) -> int:
    return int(max(settings.generator_min_speed, min(settings.generator_max_speed, int(speed))))


def batch_size_for(speed: int) -> int:
    return max(1, min(MAX_BATCH, int(speed) // BATCHES_PER_SEC))


class SpeedController:
    def __init__(self, provider: Any) -> None:
        self._provider = provider
        self.speed = clamp_speed(settings.default_generator_speed)
        self._last_fetch = 0.0
        self._next_at: float | None = None
        self.allowed: float = float(self.speed)
        self.bp_reason: str | None = None
        self.bp_cuts = 0
        self.cycle_ms: deque[float] = deque(maxlen=BP_WINDOW)
        self._last_step = 0.0
        self.slo_ms = BP_SLO_MS

    def _apply_target(self, new: int) -> None:
        # без тиску allowed = цільова; під тиском лишаємо зменшене значення (не вище нової цілі)
        if self.allowed >= self.speed or self.bp_reason is None:
            self.allowed = float(new)
        self.allowed = min(self.allowed, float(new))
        self.speed = new

    def set_local(self, speed: int) -> int:
        self._apply_target(clamp_speed(speed))
        self._last_fetch = time.monotonic()
        return self.speed

    @property
    def effective(self) -> int:
        return max(settings.generator_min_speed, int(min(self.speed, self.allowed)))

    def observe(self, cycle_ms: float) -> None:
        """Відгук від запису (backpressure): час циклу одного батчу в мс."""
        self.cycle_ms.append(cycle_ms)
        now = time.monotonic()
        if len(self.cycle_ms) < 3 or now - self._last_step < BP_STEP_SEC:
            return
        med = sorted(self.cycle_ms)[len(self.cycle_ms) // 2]
        self._last_step = now
        if med > self.slo_ms:
            new = max(float(settings.generator_min_speed), self.allowed * BP_DECREASE)
            if new < self.allowed:
                self.bp_cuts += 1
                self.bp_reason = f"запис батчу {med:.0f} мс > SLO {self.slo_ms:.0f} мс"
                log.warning("Backpressure: сховища не встигають (%s) — швидкість генератора %d → %d зап/с",
                            self.bp_reason, int(self.allowed), int(new))
                self.allowed = new
                self.cycle_ms.clear()
        elif self.allowed < self.speed:
            self.allowed = min(float(self.speed), self.allowed + max(5.0, self.speed * BP_INCREASE_FRAC))
            if self.allowed >= self.speed:
                log.info("Backpressure знято: генератор знову на цільовій швидкості %d зап/с", self.speed)
                self.bp_reason = None

    def bp_status(self) -> dict[str, Any]:
        med = sorted(self.cycle_ms)[len(self.cycle_ms) // 2] if self.cycle_ms else 0.0
        return {"allowed_rps": self.effective, "target_rps": self.speed, "active": self.allowed < self.speed,
                "reason": self.bp_reason if self.allowed < self.speed else None,
                "cycle_ms_median": round(med, 1), "slo_ms": self.slo_ms, "cuts": self.bp_cuts}

    async def fetch(self) -> int:
        """Прочитати швидкість з Redis (якщо доступний), інакше лишити локальну."""
        try:
            redis = await self._provider.redis()
            val = await asyncio.wait_for(redis.get_generator_speed(), 0.5)
            new = clamp_speed(val)
            if new != self.speed:
                self._apply_target(new)
        except Exception:
            pass
        self._last_fetch = time.monotonic()
        return self.speed

    async def current(self) -> int:
        if time.monotonic() - self._last_fetch >= REFRESH_SEC:
            await self.fetch()
        return self.speed

    @property
    def batch_size(self) -> int:
        return batch_size_for(self.effective)

    def reset_schedule(self) -> None:
        self._next_at = None

    async def throttle(self, n: int) -> None:
        """Почекати стільки, щоб середня швидкість = self.speed записів/с."""
        now = time.monotonic()
        if self._next_at is None:
            self._next_at = now
        self._next_at += n / max(1, self.effective)
        delay = self._next_at - now
        if delay > 0:
            await asyncio.sleep(delay)
        elif delay < -1.0:
            self._next_at = now
        else:
            await asyncio.sleep(0)  # віддати керування event loop
