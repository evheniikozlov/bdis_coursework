"""Тести MongoDB — реалізує Женя.

Тести працюють з реальною MongoDB через motor.
Потрібен запущений mongod на localhost:27017
(або mongos через docker compose).
"""

from __future__ import annotations

import asyncio
import os

import pytest
import pytest_asyncio

# Перевірка доступності MongoDB (ping + auth через реальну операцію)
try:
    from motor.motor_asyncio import AsyncIOMotorClient

    _client = AsyncIOMotorClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)
    _db = _client["podcasts_test_probe"]
    # ping проходить без auth, тому перевіряємо реальну операцію
    asyncio.get_event_loop().run_until_complete(
        _db.probe.insert_one({"_probe": True})
    )
    asyncio.get_event_loop().run_until_complete(_db.probe.drop())
    _client.close()
    MONGO_AVAILABLE = True
except Exception:
    MONGO_AVAILABLE = False

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not MONGO_AVAILABLE, reason="MongoDB not available on localhost:27017"),
]

# Перевизначаємо налаштування для тестів
os.environ["MONGO_URI"] = "mongodb://localhost:27017"
os.environ["MONGO_DB"] = "podcasts_test"


@pytest_asyncio.fixture
async def mongo_service():
    """Створює MongoService з тестовою базою та чистить після тесту."""
    from app.services.mongodb_service import MongoService

    svc = MongoService()
    # Підмінюємо базу на тестову
    await svc.startup()
    # Перевизначаємо на тестову БД
    svc._db = svc._client["podcasts_test"]
    svc._collection = svc._db.episodes
    # Створюємо індекси в тестовій БД
    await svc._collection.create_index("episode_id", unique=True)
    await svc._collection.create_index("show_id")
    await svc._collection.create_index("topics")
    await svc._collection.create_index("year")
    await svc._collection.create_index("language")
    await svc._collection.create_index("duration_sec")
    await svc._collection.create_index("published")

    # Очищаємо колекцію перед тестом
    await svc._collection.delete_many({})

    yield svc

    # Очищаємо після тесту
    await svc._collection.delete_many({})
    await svc.shutdown()


@pytest.fixture
def sample_episode() -> dict:
    return {
        "episode_id": "ep_test_001",
        "show_id": "show_test_001",
        "show_title": "Test Podcast",
        "title": "Test Episode About Machine Learning",
        "description": "This is a test episode about neural networks.",
        "topics": ["ml"],
        "host_ids": ["p_00001"],
        "guest_ids": ["p_00002"],
        "guest_names": ["Test Guest"],
        "published": "2024-01-15",
        "year": 2024,
        "duration_sec": 3600,
        "language": "en",
    }


@pytest.fixture
def sample_episodes() -> list[dict]:
    return [
        {
            "episode_id": f"ep_bulk_{i:03d}",
            "show_id": "show_test_001" if i < 3 else "show_test_002",
            "show_title": "Podcast A" if i < 3 else "Podcast B",
            "title": f"Episode {i}",
            "description": f"Description for episode {i}",
            "topics": ["ml"] if i % 2 == 0 else ["science"],
            "host_ids": ["p_00001"],
            "guest_ids": [],
            "guest_names": [],
            "published": f"2024-01-{10 + i:02d}",
            "year": 2024 if i < 4 else 2023,
            "duration_sec": 1800 + i * 600,
            "language": "en" if i < 4 else "uk",
        }
        for i in range(5)
    ]


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


class TestCRUD:
    async def test_create_and_get(self, mongo_service, sample_episode):
        from app.models.episode import EpisodeCreate

        ep = await mongo_service.create_episode(EpisodeCreate(**sample_episode))
        assert ep.episode_id == "ep_test_001"
        assert ep.title == "Test Episode About Machine Learning"

        card = await mongo_service.get_episode("ep_test_001")
        assert card is not None
        assert card.episode_id == "ep_test_001"
        assert card.show_title == "Test Podcast"

    async def test_get_nonexistent(self, mongo_service):
        result = await mongo_service.get_episode("ep_nonexistent")
        assert result is None

    async def test_update(self, mongo_service, sample_episode):
        from app.models.episode import EpisodeCreate

        await mongo_service.create_episode(EpisodeCreate(**sample_episode))

        updated = await mongo_service.update_episode(
            "ep_test_001", {"title": "Updated Title", "duration_sec": 7200}
        )
        assert updated is not None
        assert updated.title == "Updated Title"
        assert updated.duration_sec == 7200

    async def test_update_nonexistent(self, mongo_service):
        result = await mongo_service.update_episode("ep_nonexistent", {"title": "X"})
        assert result is None

    async def test_delete(self, mongo_service, sample_episode):
        from app.models.episode import EpisodeCreate

        await mongo_service.create_episode(EpisodeCreate(**sample_episode))

        assert await mongo_service.delete_episode("ep_test_001") is True
        assert await mongo_service.get_episode("ep_test_001") is None

    async def test_delete_nonexistent(self, mongo_service):
        assert await mongo_service.delete_episode("ep_nonexistent") is False


# ---------------------------------------------------------------------------
# Bulk insert
# ---------------------------------------------------------------------------


class TestBulkInsert:
    async def test_bulk_insert(self, mongo_service, sample_episodes):
        count = await mongo_service.bulk_insert_episodes(sample_episodes)
        assert count == 5
        assert await mongo_service.total_count() == 5

    async def test_bulk_insert_duplicates_ignored(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        # Повторний insert — дублікати ігноруються
        count = await mongo_service.bulk_insert_episodes(sample_episodes)
        assert count == 0
        assert await mongo_service.total_count() == 5

    async def test_bulk_insert_empty(self, mongo_service):
        count = await mongo_service.bulk_insert_episodes([])
        assert count == 0


# ---------------------------------------------------------------------------
# Фільтрація (list_episodes)
# ---------------------------------------------------------------------------


class TestListEpisodes:
    async def test_list_all(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        result = await mongo_service.list_episodes()
        assert result.total == 5
        assert len(result.items) == 5

    async def test_filter_by_topic(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        result = await mongo_service.list_episodes(topic="ml")
        # episodes 0, 2, 4 have "ml"
        assert result.total == 3
        for item in result.items:
            assert "ml" in item.topics

    async def test_filter_by_year(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        result = await mongo_service.list_episodes(year=2023)
        assert result.total == 1
        assert result.items[0].episode_id == "ep_bulk_004"

    async def test_filter_by_language(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        result = await mongo_service.list_episodes(language="uk")
        assert result.total == 1

    async def test_filter_by_duration(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        # duration_sec: 1800, 2400, 3000, 3600, 4200
        result = await mongo_service.list_episodes(min_duration=3000, max_duration=4000)
        assert result.total == 2  # 3000 and 3600

    async def test_pagination(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        page1 = await mongo_service.list_episodes(page=1, page_size=2)
        assert len(page1.items) == 2
        assert page1.total == 5
        assert page1.pages == 3

        page2 = await mongo_service.list_episodes(page=2, page_size=2)
        assert len(page2.items) == 2

        page3 = await mongo_service.list_episodes(page=3, page_size=2)
        assert len(page3.items) == 1

    async def test_sorted_by_published_desc(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        result = await mongo_service.list_episodes()
        dates = [item.published for item in result.items]
        assert dates == sorted(dates, reverse=True)


# ---------------------------------------------------------------------------
# Агрегації
# ---------------------------------------------------------------------------


class TestAggregations:
    async def test_count_by_topic(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        counts = await mongo_service.count_by_topic()
        assert counts["ml"] == 3  # episodes 0, 2, 4
        assert counts["science"] == 2  # episodes 1, 3

    async def test_avg_duration_by_topic(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        avgs = await mongo_service.avg_duration_by_topic()
        # ml: (1800 + 3000 + 4200) / 3 = 3000
        assert avgs["ml"] == pytest.approx(3000.0)
        # science: (2400 + 3600) / 2 = 3000
        assert avgs["science"] == pytest.approx(3000.0)

    async def test_total_count(self, mongo_service, sample_episodes):
        assert await mongo_service.total_count() == 0
        await mongo_service.bulk_insert_episodes(sample_episodes)
        assert await mongo_service.total_count() == 5


# ---------------------------------------------------------------------------
# get_show
# ---------------------------------------------------------------------------


class TestGetShow:
    async def test_get_show(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        show = await mongo_service.get_show("show_test_001")
        assert show is not None
        assert show.show_id == "show_test_001"
        assert show.show_title == "Podcast A"
        assert show.episode_count == 3

    async def test_get_show_nonexistent(self, mongo_service):
        result = await mongo_service.get_show("show_nonexistent")
        assert result is None

    async def test_get_show_recent_episodes(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        show = await mongo_service.get_show("show_test_001")
        assert show is not None
        assert len(show.recent_episodes) == 3
        # Перевіряємо що відсортовані по published desc
        dates = [e["published"] for e in show.recent_episodes]
        assert dates == sorted(dates, reverse=True)
