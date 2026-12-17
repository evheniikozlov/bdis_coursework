"""Outbox — черга відкладених записів у вторинні сховища (Elasticsearch, Neo4j).

MongoDB — джерело правди. Якщо запис у ES/Neo4j не вдався (БД лежить,
таймаут, частковий bulk), ми НЕ втрачаємо його і НЕ блокуємо генератор:
episode_id потрапляє в outbox, а Reconciler пізніше перечитує документи з
MongoDB і дозаписує їх (ідемпотентно: ES index by _id, Neo4j MERGE).

Зберігання: Redis list `outbox:{db}` (переживає рестарт бекенду). Якщо
Redis теж недоступний — обмежена in-memory черга (deque).
Ліміт розміру: settings.outbox_max_size. Якщо перевищено — прапорець
needs_resync[db]=True, нові id більше не додаються (не роздуваємо Redis),
а reconciler виконає повний resync з MongoDB.

Також тут — circuit breaker на кожну вторинну БД: після збою запису
генератор кілька секунд пише id одразу в outbox, не чекаючи таймаутів
недоступної БД (швидкість генерації не падає під час аварії).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

from app.config import settings
from app.core.errors import CircuitBreaker

log = logging.getLogger("app.loader.outbox")

SECONDARY_DBS = ("elastic", "neo4j")
NEEDS_RESYNC_KEY = "outbox:needs_resync"
REDIS_OP_TIMEOUT = 1.5
GROWTH_LOG_INTERVAL = 5.0


class Outbox:
    def __init__(self, provider: Any, max_size: int | None = None) -> None:
        self._provider = provider  # має async redis()
        self.max_size = max_size or settings.outbox_max_size
        self._memory: dict[str, deque[str]] = {db: deque() for db in SECONDARY_DBS}
        self.needs_resync: dict[str, bool] = {db: False for db in SECONDARY_DBS}
        self.breakers: dict[str, CircuitBreaker] = {
            db: CircuitBreaker(db, cooldown=2.0, max_cooldown=10.0) for db in SECONDARY_DBS
        }
        self._redis_sizes: dict[str, int] = {db: 0 for db in SECONDARY_DBS}
        self._last_growth_log = 0.0
        self._flags_loaded = False

    # --- допоміжне ---

    async def _redis(self) -> Any | None:
        try:
            return await self._provider.redis()
        except Exception:
            return None

    async def _persist_flags(self) -> None:
        r = await self._redis()
        if r is None:
            return
        try:
            await asyncio.wait_for(r.set_json(NEEDS_RESYNC_KEY, self.needs_resync), REDIS_OP_TIMEOUT)
        except Exception:
            pass

    async def load_flags(self) -> None:
        """Відновити needs_resync з Redis (після рестарту бекенду)."""
        if self._flags_loaded:
            return
        r = await self._redis()
        if r is None:
            return
        try:
            flags = await asyncio.wait_for(r.get_json(NEEDS_RESYNC_KEY), REDIS_OP_TIMEOUT)
            if isinstance(flags, dict):
                for db in SECONDARY_DBS:
                    self.needs_resync[db] = bool(flags.get(db, False)) or self.needs_resync[db]
            self._flags_loaded = True
        except Exception:
            pass

    async def set_needs_resync(self, db: str, value: bool) -> None:
        if self.needs_resync.get(db) != value:
            self.needs_resync[db] = value
            if value:
                log.warning("Outbox %s переповнений (> %d) — потрібен повний resync з MongoDB", db, self.max_size)
            await self._persist_flags()

    # --- API ---

    async def push(self, db: str, ids: list[str]) -> int:
        """Додати id у чергу. Повертає новий розмір (або -1, якщо черга вимкнена через needs_resync)."""
        if not ids:
            return await self.size(db)
        if self.needs_resync.get(db):
            return -1  # повний resync однаково покриє ці записи
        size: int | None = None
        r = await self._redis()
        if r is not None:
            try:
                size = await asyncio.wait_for(r.outbox_push(db, ids), REDIS_OP_TIMEOUT)
                self._redis_sizes[db] = size
                size += len(self._memory[db])
            except Exception as e:
                log.warning("Outbox: Redis недоступний (%s) — %d id у пам'ять", e.__class__.__name__, len(ids))
                size = None
        if size is None:
            self._memory[db].extend(ids)
            size = len(self._memory[db]) + self._redis_sizes[db]
        if size > self.max_size:
            await self.set_needs_resync(db, True)
        now = time.monotonic()
        if now - self._last_growth_log > GROWTH_LOG_INTERVAL:
            self._last_growth_log = now
            log.warning("Outbox %s: %d відкладених записів (БД недоступна або повільна)", db, size)
        return size

    async def pop(self, db: str, count: int) -> list[str]:
        """Забрати до count id (спершу з пам'яті, потім з Redis)."""
        out: list[str] = []
        mem = self._memory[db]
        while mem and len(out) < count:
            out.append(mem.popleft())
        if len(out) < count:
            r = await self._redis()
            if r is not None:
                try:
                    got = await asyncio.wait_for(r.outbox_pop(db, count - len(out)), REDIS_OP_TIMEOUT)
                    out.extend(got)
                    self._redis_sizes[db] = max(0, self._redis_sizes[db] - len(got))
                except Exception:
                    pass
        return out

    async def requeue(self, db: str, ids: list[str]) -> None:
        """Повернути id після невдалої спроби (ігнорує needs_resync-обмеження лише для пам'яті)."""
        if not ids:
            return
        if self.needs_resync.get(db):
            return
        r = await self._redis()
        if r is not None:
            try:
                self._redis_sizes[db] = await asyncio.wait_for(r.outbox_push(db, ids), REDIS_OP_TIMEOUT)
                return
            except Exception:
                pass
        self._memory[db].extend(ids)

    async def size(self, db: str) -> int:
        n = len(self._memory[db])
        r = await self._redis()
        if r is not None:
            try:
                self._redis_sizes[db] = await asyncio.wait_for(r.outbox_size(db), REDIS_OP_TIMEOUT)
            except Exception:
                pass
        return n + self._redis_sizes[db]

    def cached_size(self, db: str) -> int:
        """Розмір без звернення до Redis (для метрик раз на секунду)."""
        return len(self._memory[db]) + self._redis_sizes[db]

    async def clear(self, db: str) -> int:
        """Очистити чергу (перед повним resync)."""
        removed = len(self._memory[db])
        self._memory[db].clear()
        while True:
            got = await self.pop(db, 5000)
            if not got:
                break
            removed += len(got)
        self._redis_sizes[db] = 0
        return removed

    # --- circuit breaker ---

    def available(self, db: str) -> bool:
        return self.breakers[db].allow()

    def mark_failed(self, db: str) -> None:
        self.breakers[db].record_failure()

    def mark_ok(self, db: str) -> None:
        self.breakers[db].record_success()

    async def info(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for db in SECONDARY_DBS:
            out[db] = {
                "size": await self.size(db),
                "needs_resync": self.needs_resync[db],
                "memory": len(self._memory[db]),
                "breaker_open": self.breakers[db].is_open,
            }
        out["max_size"] = self.max_size
        return out
