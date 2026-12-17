"""Тіньовий читач — фонове навантаження читанням із заданою інтенсивністю.

Імітує користувачів: rps операцій за секунду (0..settings.shadow_max_rps)
з міксом: пошук 50%, картка епізоду 20%, список з фільтрами 15%, граф 15%.
Викликає ШАР ЗАСТОСУНКУ (Queries) з origin="shadow" — тому кеш, метрики
латентності та історія запитів працюють так само, як для реальних
користувачів.

Запити здебільшого унікальні (комбінації слів із корпусу + фільтри), а
частка повторів контрольована: repeat_ratio ≤ settings.shadow_max_repeat_ratio
(з такою ймовірністю береться запит з історії; фактична частка повторів
рахується у ковзному вікні останніх 20 000 операцій і показується в UI).

Конкурентність обмежена (MAX_CONCURRENCY задач у польоті): якщо БД гальмує і всі слоти зайняті,
нова операція не створюється (лічильник dropped), тож повільна БД не
породжує необмежену кількість задач.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.text import STOP_WORDS, tokenize
from app.loader.data_loader import resolve_corpus
from app.models.search import SearchRequest

log = logging.getLogger("app.loader.shadow")

MIX = {"search": 0.5, "episode": 0.2, "list": 0.15, "graph": 0.15}
CONFIG_KEY = "shadow:config"
MAX_CONCURRENCY = 64
VOCAB_LINES = 2000
REPEAT_WINDOW = 20_000
HISTORY_SIZE = 500
TICK_SEC = 0.05

FALLBACK_WORDS = [
    "машинне", "навчання", "нейронні", "мережі", "історія", "україни", "наука", "космос", "фізика",
    "кіно", "режисер", "фільм", "стартап", "інвестиції", "трансформери", "дані", "мозок", "епоха",
    "machine", "learning", "startup", "cinema", "history", "science", "bert", "dropout",
]
TOPICS = ["ml", "science", "history", "startups", "cinema"]
YEARS = [2021, 2022, 2023, 2024, 2025]


class Vocabulary:
    def __init__(self) -> None:
        self.words: list[str] = list(FALLBACK_WORDS)
        self.episode_ids: list[str] = []
        self.show_ids: list[str] = []
        self.person_ids: list[str] = []
        self.topics: list[str] = list(TOPICS)
        self.years: list[int] = list(YEARS)

    @classmethod
    def from_corpus(cls, path: Path, lines: int = VOCAB_LINES) -> "Vocabulary":
        v = cls()
        if not path.exists():
            return v
        words: set[str] = set()
        eps, shows, persons, topics, years = [], set(), set(), set(), set()
        with open(path, encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i >= lines:
                    break
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for w in tokenize(f"{d.get('title', '')} {d.get('description', '')}"):
                    if len(w) >= 4 and not w.isdigit() and w not in STOP_WORDS:
                        words.add(w)
                eps.append(d.get("episode_id"))
                shows.add(d.get("show_id"))
                persons.update(d.get("guest_ids") or [])
                persons.update(d.get("host_ids") or [])
                topics.update(d.get("topics") or [])
                if d.get("year"):
                    years.add(int(d["year"]))
        if words:
            v.words = sorted(words)
        v.episode_ids = [e for e in eps if e]
        v.show_ids = sorted(s for s in shows if s)
        v.person_ids = sorted(p for p in persons if p)
        v.topics = sorted(topics) or v.topics
        v.years = sorted(years) or v.years
        return v


class ShadowReader:
    def __init__(self, queries: Any, provider: Any = None, rng: random.Random | None = None) -> None:
        self._q = queries
        self._p = provider
        self.rng = rng or random.Random()
        self.rps = 0
        self.repeat_ratio = min(0.2, settings.shadow_max_repeat_ratio)
        self.vocab: Vocabulary | None = None
        self._task: asyncio.Task | None = None
        self._inflight: set[asyncio.Task] = set()
        self._history: deque[tuple] = deque(maxlen=HISTORY_SIZE)
        self._window: deque[tuple] = deque()
        self._window_counts: Counter = Counter()
        self._repeat_flags: deque[bool] = deque(maxlen=REPEAT_WINDOW)
        self._done_ts: deque[float] = deque(maxlen=20_000)
        self.ops = 0
        self.errors = 0
        self.dropped = 0
        self.by_kind: Counter = Counter()

    # ------------------------------------------------------------------ конфіг

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def config(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "rps": self.rps,
            "repeat_ratio": self.repeat_ratio,
            "mix": dict(MIX),
            # додаткові поля (діагностика)
            "actual_rps": self.actual_rps(),
            "actual_repeat_ratio": self.actual_repeat_ratio(),
            "ops": self.ops,
            "errors": self.errors,
            "dropped": self.dropped,
            "in_flight": len(self._inflight),
            "max_concurrency": MAX_CONCURRENCY,
        }

    def actual_rps(self, window: float = 5.0) -> float:
        cutoff = time.monotonic() - window
        n = 0
        for ts in reversed(self._done_ts):
            if ts < cutoff:
                break
            n += 1
        return round(n / window, 1)

    def actual_repeat_ratio(self) -> float:
        if not self._repeat_flags:
            return 0.0
        return round(sum(self._repeat_flags) / len(self._repeat_flags), 3)

    async def configure(self, rps: float | None = None, repeat_ratio: float | None = None) -> dict[str, Any]:
        if repeat_ratio is not None:
            self.repeat_ratio = round(max(0.0, min(settings.shadow_max_repeat_ratio, float(repeat_ratio))), 3)
        if rps is not None:
            new_rps = int(max(0, min(settings.shadow_max_rps, float(rps))))
            if new_rps != self.rps:
                log.info("Тіньовий читач: %d → %d оп/с (повтори %.0f%%)", self.rps, new_rps, self.repeat_ratio * 100)
            self.rps = new_rps
            if self.rps > 0 and not self.running:
                await self.start()
            elif self.rps == 0 and self.running:
                await self.stop()
        await self._persist()
        return self.config()

    async def _persist(self) -> None:
        if self._p is None:
            return
        try:
            redis = await self._p.redis()
            await asyncio.wait_for(redis.set_json(CONFIG_KEY, {"rps": self.rps, "repeat_ratio": self.repeat_ratio}), 1.0)
        except Exception:
            pass

    async def restore_config(self) -> None:
        """Відновити repeat_ratio з Redis. rps не відновлюється — після рестарту читач вимкнений."""
        if self._p is None:
            return
        try:
            redis = await self._p.redis()
            cfg = await asyncio.wait_for(redis.get_json(CONFIG_KEY), 1.0)
            if isinstance(cfg, dict) and "repeat_ratio" in cfg:
                self.repeat_ratio = max(0.0, min(settings.shadow_max_repeat_ratio, float(cfg["repeat_ratio"])))
        except Exception:
            pass

    # ------------------------------------------------------------------ старт/стоп

    async def start(self) -> None:
        if self.running:
            return
        if self.vocab is None:
            self.vocab = await asyncio.to_thread(Vocabulary.from_corpus, resolve_corpus())
            log.info("Тіньовий читач: словник %d слів, %d епізодів, %d людей",
                     len(self.vocab.words), len(self.vocab.episode_ids), len(self.vocab.person_ids))
        self._task = asyncio.get_running_loop().create_task(self._loop(), name="shadow-reader")
        log.info("Тіньовий читач запущено: %d оп/с, повтори ≤ %.0f%%", self.rps, self.repeat_ratio * 100)

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        for t in list(self._inflight):
            t.cancel()
        if self._inflight:
            await asyncio.gather(*self._inflight, return_exceptions=True)
        if task is not None:
            log.info("Тіньовий читач зупинено (операцій: %d, помилок: %d, відкинуто: %d)",
                     self.ops, self.errors, self.dropped)

    async def _loop(self) -> None:
        carry = 0.0
        last = time.monotonic()
        while True:
            await asyncio.sleep(TICK_SEC)
            now = time.monotonic()
            carry += self.rps * (now - last)
            last = now
            n = int(carry)
            carry -= n
            if carry > self.rps:  # не накопичувати борг після пауз
                carry = 0.0
            for _ in range(n):
                self._spawn(self.next_op())

    def _spawn(self, op: tuple) -> None:
        # Обмеження конкурентності (аналог семафора без очікування): якщо всі
        # слоти зайняті — операцію відкидаємо, а не ставимо в чергу.
        if len(self._inflight) >= MAX_CONCURRENCY:
            self.dropped += 1
            return
        task = asyncio.get_running_loop().create_task(self._run(op))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)

    # ------------------------------------------------------------------ генерація запитів

    def _make_op(self) -> tuple:
        v = self.vocab or Vocabulary()
        r = self.rng
        x = r.random()
        if x < MIX["search"]:
            words = r.sample(v.words, k=min(len(v.words), r.choice((1, 2, 2, 3))))
            topic = r.choice(v.topics) if r.random() < 0.3 else None
            page = 1 if r.random() < 0.8 else r.randint(2, 3)
            return ("search", " ".join(words), topic, page)
        x -= MIX["search"]
        if x < MIX["episode"] and v.episode_ids:
            return ("episode", r.choice(v.episode_ids))
        x -= MIX["episode"]
        if x < MIX["list"] or not v.person_ids:
            lo = r.choice((None, 600, 1200, 1800, 2400))
            hi = r.choice((None, 3000, 3600, 4800, 6000))
            return ("list", r.choice([None, *v.topics]), r.choice([None, *v.years]), lo, hi, r.randint(1, 20))
        kind = r.choice(("person", "by_guest", "collab", "common"))
        if kind == "person":
            return ("graph", "person", r.choice(v.person_ids))
        if kind == "by_guest" and v.episode_ids:
            return ("graph", "by_guest", r.choice(v.episode_ids))
        if kind == "common" and len(v.show_ids) > 1:
            a, b = r.sample(v.show_ids, 2)
            return ("graph", "common", a, b)
        return ("graph", "collab", r.choice(v.person_ids), r.choice((1, 2)))

    def next_op(self) -> tuple:
        """Наступна операція: з імовірністю repeat_ratio — повтор з історії, інакше нова (унікальна)."""
        if self._history and self.rng.random() < self.repeat_ratio:
            op = self.rng.choice(self._history)
        else:
            op = self._make_op()
            for _ in range(5):  # уникаємо випадкових повторів, щоб частка не перевищила ліміт
                if op not in self._window_counts:
                    break
                op = self._make_op()
        self._track(op)
        return op

    def _track(self, op: tuple) -> None:
        self._repeat_flags.append(op in self._window_counts)
        self._window.append(op)
        self._window_counts[op] += 1
        if len(self._window) > REPEAT_WINDOW:
            old = self._window.popleft()
            self._window_counts[old] -= 1
            if self._window_counts[old] <= 0:
                del self._window_counts[old]
        self._history.append(op)

    # ------------------------------------------------------------------ виконання

    async def _run(self, op: tuple) -> None:
        kind = op[0]
        try:
            if kind == "search":
                await self._q.search(SearchRequest(query=op[1], topic=op[2], page=op[3]), origin="shadow")
            elif kind == "episode":
                await self._q.get_episode(op[1])
            elif kind == "list":
                await self._q.list_episodes(topic=op[1], year=op[2], min_duration=op[3], max_duration=op[4], page=op[5])
            else:
                sub = op[1]
                if sub == "person":
                    await self._q.person(op[2])
                elif sub == "by_guest":
                    await self._q.recommend_by_guest(op[2])
                elif sub == "common":
                    await self._q.common_guests(op[2], op[3])
                else:
                    await self._q.collaboration_graph(op[2], depth=op[3])
            self.ops += 1
            self.by_kind[kind] += 1
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.errors += 1
            if self.errors % 100 == 1:
                log.warning("Тіньовий читач: помилка %s (%s) — усього помилок %d", kind, e.__class__.__name__, self.errors)
        finally:
            self._done_ts.append(time.monotonic())
