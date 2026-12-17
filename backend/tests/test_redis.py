"""Тести Redis — реалізує Женя.

Тести працюють з реальним Redis через redis.asyncio.
Потрібен запущений Redis на localhost:6379.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

# Перевірка доступності Redis (швидкий TCP-конект, без event loop на рівні модуля)
import socket

try:
    with socket.create_connection(("localhost", 6379), timeout=0.5):
        REDIS_AVAILABLE = True
except OSError:
    REDIS_AVAILABLE = False

requires_redis = pytest.mark.skipif(not REDIS_AVAILABLE, reason="Redis not available on localhost:6379")


@pytest_asyncio.fixture
async def redis_service():
    """RedisService, підключений до тестової БД 15 (ізольована від основних даних)."""
    from app.services.redis_service import RedisService

    svc = RedisService()
    await svc.startup()
    import redis.asyncio as aioredis

    await svc._redis.aclose()
    svc._redis = aioredis.from_url("redis://localhost:6379/15", decode_responses=True)
    await svc._redis.flushdb()
    yield svc
    await svc._redis.flushdb()
    await svc.shutdown()


# ---------------------------------------------------------------------------
# normalize_query (чиста функція — Redis не потрібен)
# ---------------------------------------------------------------------------


class TestNormalizeQuery:
    def test_basic(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("Green Energy") == "energy green"

    def test_already_sorted(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("alpha beta") == "alpha beta"

    def test_mixed_case(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        # стемер: learning → learn, machine → machin
        assert svc.normalize_query("Machine LEARNING Deep") == "deep learn machin"

    def test_single_word(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("Python") == "python"

    def test_extra_spaces(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("  hello   world  ") == "hello world"

    def test_ukrainian_word_forms(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("Машинне навчання") == svc.normalize_query("навчання машинного")


# ---------------------------------------------------------------------------
# Cache get/set
# ---------------------------------------------------------------------------


@requires_redis
class TestCache:
    async def test_set_and_get(self, redis_service):
        data = {"hits": [{"title": "Episode 1"}], "total": 1}
        await redis_service.set_cached("Green Energy", data)

        result = await redis_service.get_cached("Green Energy")
        assert result == data

    async def test_normalized_key_match(self, redis_service):
        """'Green Energy' та 'energy green' повинні давати один і той же кеш."""
        data = {"result": "test"}
        await redis_service.set_cached("Green Energy", data)

        result = await redis_service.get_cached("energy green")
        assert result == data

    async def test_cache_miss(self, redis_service):
        result = await redis_service.get_cached("nonexistent query")
        assert result is None

    async def test_ttl(self, redis_service):
        await redis_service.set_cached("ttl test", {"data": 1}, ttl=1)

        # Має бути в кеші
        result = await redis_service.get_cached("ttl test")
        assert result is not None

        # Чекаємо більше TTL
        import asyncio
        await asyncio.sleep(1.5)

        result = await redis_service.get_cached("ttl test")
        assert result is None


# ---------------------------------------------------------------------------
# Invalidate
# ---------------------------------------------------------------------------


@requires_redis
class TestInvalidate:
    async def test_invalidate_by_pattern(self, redis_service):
        await redis_service.set_cached("ml topic search", {"r": 1})
        await redis_service.set_cached("ml deep learning", {"r": 2})
        await redis_service.set_cached("science podcast", {"r": 3})

        deleted = await redis_service.invalidate("ml")
        assert deleted == 2

        # ml ключі видалено
        assert await redis_service.get_cached("ml topic search") is None
        # science залишився
        assert await redis_service.get_cached("science podcast") is not None

    async def test_invalidate_no_match(self, redis_service):
        await redis_service.set_cached("test query", {"r": 1})
        deleted = await redis_service.invalidate("nonexistent")
        assert deleted == 0


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


@requires_redis
class TestStats:
    async def test_incr_stat(self, redis_service):
        val = await redis_service.incr_stat("total_queries")
        assert val == 1
        val = await redis_service.incr_stat("total_queries")
        assert val == 2
        val = await redis_service.incr_stat("total_queries", 5)
        assert val == 7

    async def test_get_stats_empty(self, redis_service):
        stats = await redis_service.get_stats()
        assert stats.total_queries == 0
        assert stats.cache_hits == 0
        assert stats.cache_misses == 0
        assert stats.hit_rate == 0.0

    async def test_get_stats_with_data(self, redis_service):
        await redis_service.incr_stat("total_queries", 10)
        await redis_service.incr_stat("cache_hits", 7)
        await redis_service.incr_stat("cache_misses", 3)

        stats = await redis_service.get_stats()
        assert stats.total_queries == 10
        assert stats.cache_hits == 7
        assert stats.cache_misses == 3
        assert stats.hit_rate == pytest.approx(0.7)


# ---------------------------------------------------------------------------
# Generator speed
# ---------------------------------------------------------------------------


@requires_redis
class TestGeneratorSpeed:
    async def test_default_speed(self, redis_service):
        speed = await redis_service.get_generator_speed()
        assert speed == 100

    async def test_set_and_get_speed(self, redis_service):
        await redis_service.set_generator_speed(500)
        speed = await redis_service.get_generator_speed()
        assert speed == 500

    async def test_update_speed(self, redis_service):
        await redis_service.set_generator_speed(200)
        await redis_service.set_generator_speed(50)
        speed = await redis_service.get_generator_speed()
        assert speed == 50


# ---------------------------------------------------------------------------
# Епоха кешу, історія запитів, outbox, JSON-стан
# ---------------------------------------------------------------------------


@requires_redis
class TestExtensions:
    async def test_ping(self, redis_service):
        assert await redis_service.ping() >= 0

    async def test_epoch(self, redis_service):
        assert await redis_service.get_epoch() == 0
        assert await redis_service.bump_epoch() == 1
        assert await redis_service.bump_epoch() == 2
        assert await redis_service.get_epoch() == 2

    async def test_json_ttl_and_keys_count(self, redis_service):
        await redis_service.set_json("search:v1:a|||||1|20", {"total": 1}, ttl=60)
        await redis_service.set_json("search:v1:b|||||1|20", {"total": 2}, ttl=60)
        await redis_service.set_json("loader:offset", 5)
        assert await redis_service.get_json("search:v1:a|||||1|20") == {"total": 1}
        assert await redis_service.get_json("loader:offset") == 5
        assert await redis_service.cache_keys_count() == 2
        assert await redis_service.invalidate("") == 2
        assert await redis_service.get_json("loader:offset") == 5  # стан не чіпаємо

    async def test_recent_queries_by_origin(self, redis_service):
        await redis_service.push_recent_query({"query": "u1", "origin": "user", "ts": 1})
        await redis_service.push_recent_query({"query": "s1", "origin": "shadow", "ts": 2})
        await redis_service.push_recent_query({"query": "u2", "origin": "user", "ts": 3})
        assert [x["query"] for x in await redis_service.get_recent_queries(10)] == ["u2", "u1"]
        assert [x["query"] for x in await redis_service.get_recent_queries(10, origin="shadow")] == ["s1"]
        assert [x["query"] for x in await redis_service.get_recent_queries(10, origin="all")] == ["u2", "s1", "u1"]

    async def test_outbox_fifo(self, redis_service):
        assert await redis_service.outbox_push("elastic", ["a", "b", "c"]) == 3
        assert await redis_service.outbox_size("elastic") == 3
        assert await redis_service.outbox_pop("elastic", 2) == ["a", "b"]
        assert await redis_service.outbox_pop("elastic", 5) == ["c"]
        assert await redis_service.outbox_pop("elastic", 5) == []

    async def test_incr_stats_pipeline(self, redis_service):
        await redis_service.incr_stats({"total_queries": 2, "cache_hits": 1})
        stats = await redis_service.get_stats()
        assert stats.total_queries == 2 and stats.cache_hits == 1


async def test_unreachable_redis_raises_fast_and_breaker_opens():
    """Redis недоступний → ConnectionError швидко (без зависання), далі — breaker."""
    import time

    from redis.exceptions import ConnectionError as RedisConnectionError

    from app.services.redis_service import RedisService

    svc = RedisService()
    await svc.startup()
    import redis.asyncio as aioredis

    await svc._redis.aclose()
    svc._redis = aioredis.from_url("redis://127.0.0.1:1/0", decode_responses=True, socket_connect_timeout=0.5)
    t0 = time.perf_counter()
    with pytest.raises(RedisConnectionError):
        await svc.get_epoch()
    with pytest.raises(RedisConnectionError):
        await svc.get_epoch()  # breaker відкритий — навіть не пробує
    assert time.perf_counter() - t0 < 3
    await svc.shutdown()
