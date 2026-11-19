"""Redis сервіс — реалізує Женя.

Використовує redis.asyncio для кешування та лічильників.
Нормалізація запитів: lowercase + сортування слів за алфавітом.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import redis.asyncio as aioredis

from app.config import settings
from app.models.stats import CacheStats
from app.services.base import RedisServiceBase

log = logging.getLogger(__name__)


class RedisService(RedisServiceBase):
    """Реалізація кешування та стану через Redis."""

    def __init__(self) -> None:
        self._redis: aioredis.Redis | None = None

    # --- Lifecycle ---

    async def startup(self) -> None:
        self._redis = aioredis.from_url(
            settings.redis_url, decode_responses=True
        )
        log.info("RedisService started, connected to %s", settings.redis_url)

    async def shutdown(self) -> None:
        if self._redis:
            await self._redis.close()
            log.info("RedisService shutdown")

    # --- Нормалізація запитів ---

    def normalize_query(self, query: str) -> str:
        return " ".join(sorted(query.lower().split()))

    # --- Кеш пошуку ---

    async def get_cached(self, query: str) -> Any | None:
        key = f"cache:{self.normalize_query(query)}"
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def set_cached(
        self, query: str, result: Any, ttl: int = 300
    ) -> None:
        key = f"cache:{self.normalize_query(query)}"
        await self._redis.setex(key, ttl, json.dumps(result))

    async def invalidate(self, pattern: str) -> int:
        count = 0
        async for key in self._redis.scan_iter(match=f"cache:*{pattern}*"):
            await self._redis.delete(key)
            count += 1
        return count

    # --- Лічильники статистики ---

    async def incr_stat(self, key: str, amount: int = 1) -> int:
        return await self._redis.incrby(f"stat:{key}", amount)

    async def get_stats(self) -> CacheStats:
        values = await self._redis.mget(
            "stat:total_queries", "stat:cache_hits", "stat:cache_misses"
        )
        total = int(values[0] or 0)
        hits = int(values[1] or 0)
        misses = int(values[2] or 0)
        return CacheStats(
            total_queries=total,
            cache_hits=hits,
            cache_misses=misses,
            hit_rate=hits / total if total > 0 else 0.0,
        )

    async def reset_stats(self) -> None:
        await self._redis.delete("stat:total_queries", "stat:cache_hits", "stat:cache_misses", "stat:total_records")

    # --- Конфігурація генератора ---

    async def set_generator_speed(self, records_per_sec: int) -> None:
        await self._redis.set("config:generator_speed", records_per_sec)

    async def get_generator_speed(self) -> int:
        val = await self._redis.get("config:generator_speed")
        return int(val) if val is not None else 100
