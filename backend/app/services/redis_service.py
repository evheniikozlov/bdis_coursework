"""Redis сервіс — кеш пошуку, лічильники, стан генератора, outbox, історія запитів.

Схема ключів:
  search:v{epoch}:{normalized}|{topic}|{year}|{min}|{max}|{page}|{page_size}
                                — JSON SearchResponse, SETEX ttl=settings.cache_ttl_sec
  cache:epoch                   — епоха кешу (INCR при записі даних => старі ключі
                                  стають недосяжними і вмирають по TTL; без SCAN/DEL)
  cache:{normalized}            — legacy-кеш get_cached/set_cached (сумісність)
  stat:total_queries | stat:cache_hits | stat:cache_misses | stat:total_records
  config:generator_speed        — швидкість генератора (записів/с)
  recent:queries                — LPUSH+LTRIM історія запитів користувачів
  recent:queries:shadow         — історія запитів тіньового читача (окремо, щоб не витісняла)
  outbox:elastic | outbox:neo4j — RPUSH/LPOP черги відкладених записів
  loader:offset | loader:cycle | shadow:config | outbox:needs_resync — JSON-стан

Відмовостійкість: короткі socket-таймаути (1 с) + власний circuit breaker:
після помилки з'єднання наступні виклики 1–5 с одразу кидають
ConnectionError, не чекаючи таймауту (кеш просто пропускається).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import redis.asyncio as aioredis
from redis import exceptions as redis_exc

from app.config import settings
from app.core.errors import CircuitBreaker
from app.core.text import normalize_query as _normalize
from app.models.stats import CacheStats
from app.services.base import RedisServiceBase

log = logging.getLogger(__name__)

EPOCH_KEY = "cache:epoch"
SEARCH_PREFIX = "search:"
LEGACY_PREFIX = "cache:"
RECENT_KEY = "recent:queries"
RECENT_STORE_MIN = 200
STAT_KEYS = ("stat:total_queries", "stat:cache_hits", "stat:cache_misses", "stat:total_records")


def recent_key(origin: str) -> str:
    return RECENT_KEY if origin in ("user", "", None) else f"{RECENT_KEY}:{origin}"


class RedisService(RedisServiceBase):
    """Реалізація кешування та стану через Redis (redis.asyncio)."""

    def __init__(self) -> None:
        self._redis: aioredis.Redis | None = None
        self._breaker = CircuitBreaker("redis", cooldown=1.0, max_cooldown=5.0)

    # --- Lifecycle ---

    async def startup(self) -> None:
        self._redis = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
            health_check_interval=15,
            retry_on_timeout=False,
        )
        log.info("RedisService started (%s)", settings.redis_url)

    async def shutdown(self) -> None:
        if self._redis:
            await self._redis.aclose()
            log.info("RedisService shutdown")

    # --- Обгортка: таймінг + circuit breaker ---

    @property
    def r(self) -> aioredis.Redis:
        if self._redis is None:
            raise redis_exc.ConnectionError("RedisService is not started")
        if not self._breaker.allow():
            raise redis_exc.ConnectionError("Redis недоступний (circuit breaker відкритий)")
        return self._redis

    async def _call(self, op: str, coro: Any, note: str = "") -> Any:
        t0 = time.perf_counter()
        try:
            result = await coro
        except (redis_exc.ConnectionError, redis_exc.TimeoutError, OSError) as e:
            if not self._breaker.is_open:
                log.warning("Redis недоступний (%s: %s) — деградований режим без кешу", op, e.__class__.__name__)
            self._breaker.record_failure()
            raise
        self._breaker.record_success()
        if log.isEnabledFor(logging.DEBUG):
            log.debug("redis.%s %.2fms%s", op, (time.perf_counter() - t0) * 1000, f" {note}" if note else "")
        return result

    async def ping(self) -> float:
        t0 = time.perf_counter()
        await self._call("ping", self.r.ping())
        return round((time.perf_counter() - t0) * 1000, 2)

    # --- Нормалізація запитів ---

    def normalize_query(self, query: str) -> str:
        return _normalize(query)

    # --- Legacy-кеш (cache:{normalized}) ---

    async def get_cached(self, query: str) -> Any | None:
        raw = await self._call("get", self.r.get(f"{LEGACY_PREFIX}{self.normalize_query(query)}"))
        return None if raw is None else json.loads(raw)

    async def set_cached(self, query: str, result: Any, ttl: int = 300) -> None:
        key = f"{LEGACY_PREFIX}{self.normalize_query(query)}"
        await self._call("setex", self.r.setex(key, ttl, json.dumps(result, ensure_ascii=False)))

    async def invalidate(self, pattern: str) -> int:
        """Видалити ключі кешу (search:* та legacy cache:*), що містять pattern. "" — усі."""
        r = self.r
        count = 0
        for prefix in (SEARCH_PREFIX, LEGACY_PREFIX):
            batch: list[str] = []
            async for key in r.scan_iter(match=f"{prefix}*{pattern}*", count=1000):
                if key == EPOCH_KEY:
                    continue
                batch.append(key)
                if len(batch) >= 500:
                    count += await r.delete(*batch)
                    batch = []
            if batch:
                count += await r.delete(*batch)
        return count

    # --- Лічильники статистики ---

    async def incr_stat(self, key: str, amount: int = 1) -> int:
        return await self._call("incrby", self.r.incrby(f"stat:{key}", amount))

    async def incr_stats(self, amounts: dict[str, int]) -> None:
        pipe = self.r.pipeline(transaction=False)
        for key, amount in amounts.items():
            pipe.incrby(f"stat:{key}", amount)
        await self._call("incr_stats", pipe.execute())

    async def get_stats(self) -> CacheStats:
        values = await self._call(
            "mget", self.r.mget("stat:total_queries", "stat:cache_hits", "stat:cache_misses")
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
        await self._call("delete", self.r.delete(*STAT_KEYS))

    # --- Конфігурація генератора ---

    async def set_generator_speed(self, records_per_sec: int) -> None:
        await self._call("set", self.r.set("config:generator_speed", int(records_per_sec)))

    async def get_generator_speed(self) -> int:
        val = await self._call("get", self.r.get("config:generator_speed"))
        return int(val) if val is not None else settings.default_generator_speed

    # --- Епоха кешу ---

    async def get_epoch(self) -> int:
        val = await self._call("get", self.r.get(EPOCH_KEY), "epoch")
        return int(val) if val is not None else 0

    async def bump_epoch(self) -> int:
        return int(await self._call("incr", self.r.incr(EPOCH_KEY), "epoch"))

    async def cache_keys_count(self) -> int:
        """Кількість ключів search:* (SCAN; для метрик — прийнятна апроксимація)."""
        n = 0
        async for _ in self.r.scan_iter(match=f"{SEARCH_PREFIX}*", count=2000):
            n += 1
        return n

    # --- Історія запитів ---

    async def push_recent_query(self, item: dict[str, Any], limit: int = 50) -> None:
        key = recent_key(item.get("origin", "user"))
        pipe = self.r.pipeline(transaction=False)
        pipe.lpush(key, json.dumps(item, ensure_ascii=False))
        pipe.ltrim(key, 0, max(limit, RECENT_STORE_MIN) - 1)
        await self._call("lpush", pipe.execute(), "recent")

    async def get_recent_queries(self, limit: int = 50, origin: str = "user") -> list[dict[str, Any]]:
        keys = [recent_key("user"), recent_key("shadow")] if origin == "all" else [recent_key(origin)]
        items: list[dict[str, Any]] = []
        for key in keys:
            raw = await self._call("lrange", self.r.lrange(key, 0, max(0, limit - 1)))
            items.extend(json.loads(x) for x in raw)
        if len(keys) > 1:
            items.sort(key=lambda x: x.get("ts", 0), reverse=True)
        return items[:limit]

    # --- Outbox ---

    async def outbox_push(self, db: str, episode_ids: list[str]) -> int:
        if not episode_ids:
            return await self.outbox_size(db)
        return int(await self._call("rpush", self.r.rpush(f"outbox:{db}", *episode_ids), f"outbox:{db} n={len(episode_ids)}"))

    async def outbox_pop(self, db: str, count: int) -> list[str]:
        if count <= 0:
            return []
        res = await self._call("lpop", self.r.lpop(f"outbox:{db}", count), f"outbox:{db}")
        return list(res or [])

    async def outbox_size(self, db: str) -> int:
        return int(await self._call("llen", self.r.llen(f"outbox:{db}")))

    # --- Черга запису перед MongoDB (документи JSON-рядками, FIFO) ---

    async def queue_push(self, key: str, items: list[str]) -> int:
        if not items:
            return await self.queue_size(key)
        return int(await self._call("rpush", self.r.rpush(key, *items), f"{key} n={len(items)}"))

    async def queue_peek(self, key: str, n: int) -> list[str]:
        return list(await self._call("lrange", self.r.lrange(key, 0, max(0, n - 1)), key) or [])

    async def queue_drop_head(self, key: str, n: int) -> None:
        await self._call("ltrim", self.r.ltrim(key, n, -1), key)

    async def queue_size(self, key: str) -> int:
        return int(await self._call("llen", self.r.llen(key)))

    # --- Довільний JSON-стан / кеш ---

    async def get_json(self, key: str) -> Any | None:
        raw = await self._call("get", self.r.get(key), key if not key.startswith(SEARCH_PREFIX) else "")
        return None if raw is None else json.loads(raw)

    async def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        data = json.dumps(value, ensure_ascii=False)
        if ttl:
            await self._call("setex", self.r.setex(key, int(ttl), data))
        else:
            await self._call("set", self.r.set(key, data))

    async def delete_keys(self, *keys: str) -> int:
        if not keys:
            return 0
        return int(await self._call("delete", self.r.delete(*keys)))
