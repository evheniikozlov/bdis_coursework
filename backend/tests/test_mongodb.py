"""Тести MongoDB — реалізує Женя.

Тести працюють з реальною MongoDB через motor.
Потрібен mongos (docker compose, localhost:27017) або standalone mongod.
Використовується тестова база "podcasts_test": на шардованому кластері сервіс
сам шардує podcasts_test.episodes по {show_id: "hashed"} і створює індекси
(MongoService.ensure_schema), тож тести перевіряють ту саму схему, що й прод.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

MONGO_URI = "mongodb://localhost:27017"
TEST_DB = "podcasts_test"

# Перевірка доступності MongoDB (ping + реальна операція запису)
try:
    from pymongo import MongoClient

    _client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000)
    _client["podcasts_test_probe"].probe.insert_one({"_probe": True})
    _client.drop_database("podcasts_test_probe")
    _client.close()
    MONGO_AVAILABLE = True
except Exception:
    MONGO_AVAILABLE = False

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not MONGO_AVAILABLE, reason="MongoDB not available on localhost:27017"),
]


@pytest_asyncio.fixture
async def mongo_service():
    """MongoService на тестовій базі; колекція чиститься до і після тесту."""
    from app.services.mongodb_service import MongoService

    svc = MongoService(uri=MONGO_URI, db_name=TEST_DB)
    await svc.startup()
    assert await svc.ensure_schema() is True
    await svc._collection.delete_many({})

    yield svc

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

    async def test_bulk_insert_partial_duplicates(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes[:3])
        # Батч з 3 дублікатів + 2 нових: вставляються лише нові
        count = await mongo_service.bulk_insert_episodes(sample_episodes)
        assert count == 2
        assert await mongo_service.count_exact() == 5

    async def test_bulk_insert_does_not_mutate_input(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        # insert_many додає _id у документи — сервіс вставляє копії
        assert all("_id" not in ep for ep in sample_episodes)

    async def test_bulk_insert_non_duplicate_error_propagates(self, mongo_service, sample_episodes):
        """Помилки, що не є дублікатами (тут — порушення валідатора), пробрасуються."""
        from pymongo.errors import BulkWriteError

        await mongo_service._db.command(
            "collMod", "episodes", validator={"year": {"$type": "int"}}, validationAction="error"
        )
        try:
            bad = [dict(sample_episodes[0], episode_id="ep_bad", year="not-a-year")]
            with pytest.raises(BulkWriteError):
                await mongo_service.bulk_insert_episodes(bad + sample_episodes[1:2])
        finally:
            await mongo_service._db.command("collMod", "episodes", validator={}, validationLevel="off")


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
        assert await mongo_service.count_exact() == 5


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


# ---------------------------------------------------------------------------
# Розширення: get_many, iter_all, fallback_search, ping, drop_all
# ---------------------------------------------------------------------------


class TestExtensions:
    async def test_get_many_preserves_order(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        docs = await mongo_service.get_many(["ep_bulk_003", "ep_missing", "ep_bulk_000"])
        assert [d["episode_id"] for d in docs] == ["ep_bulk_003", "ep_bulk_000"]
        assert all("_id" not in d for d in docs)

    async def test_get_many_empty(self, mongo_service):
        assert await mongo_service.get_many([]) == []

    async def test_iter_all(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        batches = [b async for b in mongo_service.iter_all(batch_size=2)]
        assert [len(b) for b in batches] == [2, 2, 1]
        ids = {d["episode_id"] for b in batches for d in b}
        assert ids == {e["episode_id"] for e in sample_episodes}
        assert all("_id" not in d for b in batches for d in b)

    async def test_fallback_search(self, mongo_service, sample_episode):
        from app.models.episode import EpisodeCreate
        from app.models.search import SearchRequest

        await mongo_service.create_episode(EpisodeCreate(**sample_episode))
        # $text по текстовому індексу: регістронезалежно, стемінг, спецсимволи не ламають запит
        res = await mongo_service.fallback_search(SearchRequest(query="machine LEARNING"))
        assert res.total == 1
        assert res.source == "mongo-fallback"
        assert res.degraded is True
        assert res.hits[0].episode_id == "ep_test_001"
        assert "<em>Machine</em> <em>Learning</em>" in res.hits[0].highlights["title"][0]
        assert res.hits[0].score > 1  # наближена релевантність: збіги в title
        assert res.total_capped is False
        res = await mongo_service.fallback_search(SearchRequest(query="learning."))  # пунктуація ігнорується
        assert res.total == 1 and "title" in res.hits[0].highlights
        res = await mongo_service.fallback_search(SearchRequest(query=".*"))
        assert res.total == 0

    async def test_fallback_search_pagination_lower_bound(self, mongo_service, sample_episode):
        """Без count: total = скільки побачили (+1, якщо є наступна сторінка), total_capped = «N+»."""
        from app.models.episode import EpisodeCreate
        from app.models.search import SearchRequest

        for i in range(5):
            await mongo_service.create_episode(EpisodeCreate(**dict(sample_episode, episode_id=f"ep_pg_{i}")))
        res = await mongo_service.fallback_search(SearchRequest(query="machine", page=1, page_size=2))
        assert len(res.hits) == 2 and res.total == 3 and res.total_capped is True
        res = await mongo_service.fallback_search(SearchRequest(query="machine", page=3, page_size=2))
        assert len(res.hits) == 1 and res.total == 5 and res.total_capped is False

    async def test_fallback_search_cyrillic(self, mongo_service, sample_episode):
        from app.models.episode import EpisodeCreate
        from app.models.search import SearchRequest

        ep = dict(sample_episode, title="Машинне навчання для всіх")
        await mongo_service.create_episode(EpisodeCreate(**ep))
        res = await mongo_service.fallback_search(SearchRequest(query="МАШИННЕ"))
        assert res.total == 1

    async def test_ping(self, mongo_service):
        ms = await mongo_service.ping()
        assert 0 <= ms < 5000

    async def test_drop_all_keeps_schema(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        await mongo_service.drop_all()
        assert await mongo_service.count_exact() == 0
        names = {i["name"] async for i in mongo_service._collection.list_indexes()}
        assert {"show_id_1_episode_id_1", "episode_id_1", "topics_1"} <= names
        # Після drop_all вставка та ідемпотентність працюють як раніше
        assert await mongo_service.bulk_insert_episodes(sample_episodes) == 5
        assert await mongo_service.bulk_insert_episodes(sample_episodes) == 0

    async def test_update_and_delete_targeted(self, mongo_service, sample_episodes):
        await mongo_service.bulk_insert_episodes(sample_episodes)
        updated = await mongo_service.update_episode("ep_bulk_001", {"_id": "x", "title": "New"})
        assert updated is not None and updated.title == "New"
        assert await mongo_service.delete_episode("ep_bulk_001") is True
        assert await mongo_service.count_exact() == 4
