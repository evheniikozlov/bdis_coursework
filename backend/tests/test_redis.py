"""Тести Redis — реалізує Женя.

Тести працюють з реальним Redis через redis.asyncio.
Потрібен запущений Redis на localhost:6379.
"""

from __future__ import annotations

import asyncio
import os

import pytest
import pytest_asyncio

# Перевірка доступності Redis
try:
    import redis.asyncio as aioredis

    _r = aioredis.from_url("redis://localhost:6379/15", decode_responses=True)
    asyncio.get_event_loop().run_until_complete(_r.ping())
    asyncio.get_event_loop().run_until_complete(_r.close())
    REDIS_AVAILABLE = True
except Exception:
    REDIS_AVAILABLE = False

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not REDIS_AVAILABLE, reason="Redis not available on localhost:6379"),
]

# Використовуємо DB 15 для тестів (ізольована від основних даних)
os.environ["REDIS_URL"] = "redis://localhost:6379/15"


@pytest_asyncio.fixture
async def redis_service():
    """Створює RedisService та очищає тестову БД."""
    from app.services.redis_service import RedisService

    svc = RedisService()
    await svc.startup()

    # Перепідключаємо до тестової БД (db 15)
    import redis.asyncio as aioredis
    await svc._redis.close()
    svc._redis = aioredis.from_url(
        "redis://localhost:6379/15", decode_responses=True
    )

    # Очищаємо тестову БД
    await svc._redis.flushdb()

    yield svc

    # Очищаємо після тесту
    await svc._redis.flushdb()
    await svc.shutdown()


# ---------------------------------------------------------------------------
# normalize_query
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
        assert svc.normalize_query("Machine LEARNING Deep") == "deep learning machine"

    def test_single_word(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("Python") == "python"

    def test_extra_spaces(self):
        from app.services.redis_service import RedisService

        svc = RedisService()
        assert svc.normalize_query("  hello   world  ") == "hello world"


# ---------------------------------------------------------------------------
# Cache get/set
# ---------------------------------------------------------------------------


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
