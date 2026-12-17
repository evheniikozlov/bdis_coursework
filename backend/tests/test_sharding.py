"""Тести шардування та реплікації MongoDB (кластер з docker compose).

Пропускаються, якщо на localhost:27017 немає mongos (тобто не шардований кластер).

1. "Тест запису з методички": вставити документ, перевірити серіалізацію, прочитати
   через mongos, визначити шарду-власника (explain find({show_id}) -> SINGLE_SHARD)
   і переконатися, що документ є РІВНО на одній шарді — саме на цій.
2. Документи з різними show_id розподіляються по >1 шарді.
3. Ідемпотентність bulk insert (дублікати ігноруються, кількість не змінюється).
4. Реплікація: після запису з w:majority документ читається з SECONDARY шарди-власника.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

MONGO_URI = "mongodb://localhost:27017"
TEST_DB = "podcasts_test"

try:
    from pymongo import MongoClient

    _c = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000)
    IS_MONGOS = _c.admin.command("hello").get("msg") == "isdbgrid"
    N_SHARDS = len(_c.admin.command("listShards").get("shards", [])) if IS_MONGOS else 0
    _c.close()
except Exception:
    IS_MONGOS = False
    N_SHARDS = 0

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not IS_MONGOS or N_SHARDS < 2,
        reason="Немає шардованого кластера (mongos) на localhost:27017",
    ),
]


@pytest_asyncio.fixture
async def svc():
    """MongoService на podcasts_test; startup шардує колекцію по {show_id: hashed}."""
    from app.services.mongodb_service import MongoService

    s = MongoService(uri=MONGO_URI, db_name=TEST_DB)
    await s.startup()
    assert await s.ensure_schema() is True
    await s._collection.delete_many({})
    yield s
    await s._collection.delete_many({})
    await s.shutdown()


def _episode(i: int, show: str | None = None) -> dict:
    return {
        "episode_id": f"ep_shard_{i:05d}",
        "show_id": show or f"show_{i:04d}",
        "show_title": f"Show {i}",
        "title": f"Шардований епізод {i}",
        "description": "Перевірка розподілу документів по шардах",
        "topics": ["science", "ml"],
        "host_ids": ["p_00001"],
        "host_names": ["Ведучий"],
        "guest_ids": ["p_00002"],
        "guest_names": ["Гість"],
        "published": "2024-05-01",
        "year": 2024,
        "duration_sec": 3600 + i,
    }


async def _explain(coll, flt: dict) -> dict:
    return await coll.database.command(
        {"explain": {"find": coll.name, "filter": flt}, "verbosity": "executionStats"}
    )


async def _per_shard_counts(coll) -> dict[str, int]:
    out = {}
    async for d in coll.aggregate([{"$collStats": {"storageStats": {}}}]):
        out[d["shard"]] = d["storageStats"]["count"]
    return out


class TestSharding:
    async def test_collection_is_sharded_by_hashed_show_id(self, svc):
        meta = await svc._client.config.collections.find_one({"_id": f"{TEST_DB}.episodes"})
        assert meta is not None and not meta.get("dropped")
        assert dict(meta["key"]) == {"show_id": "hashed"}

    async def test_write_read_and_owner_shard(self, svc):
        """Тест запису: серіалізація, читання через mongos, рівно одна шарда-власник."""
        from app.models.episode import EpisodeCreate

        ep = _episode(1, show="show_0042")
        created = await svc.create_episode(EpisodeCreate(**ep))
        assert created.episode_id == ep["episode_id"]

        # Серіалізація: сирий документ у MongoDB має правильні BSON-типи
        raw = await svc._collection.find_one({"episode_id": ep["episode_id"]})
        assert raw is not None
        assert isinstance(raw["year"], int) and isinstance(raw["duration_sec"], int)
        assert raw["topics"] == ["science", "ml"]
        assert raw["title"] == "Шардований епізод 1"  # UTF-8 без втрат
        assert isinstance(raw["published"], str)

        # Читання через сервіс (mongos)
        card = await svc.get_episode(ep["episode_id"])
        assert card is not None and card.show_id == "show_0042"

        # Шарда-власник: запит з ключем шардування -> SINGLE_SHARD, одна шарда
        exp = await _explain(svc._collection, {"show_id": "show_0042"})
        wp = exp["queryPlanner"]["winningPlan"]
        assert wp["stage"] == "SINGLE_SHARD"
        owners = [s["shardName"] for s in wp["shards"]]
        assert len(owners) == 1
        owner = owners[0]

        # Запит БЕЗ ключа шардування -> scatter-gather на всі шарди; документ
        # повертає рівно одна шарда — та сама, що визначена вище
        exp = await _explain(svc._collection, {"episode_id": ep["episode_id"]})
        assert exp["queryPlanner"]["winningPlan"]["stage"] == "SHARD_MERGE"
        per_shard = {s["shardName"]: s["nReturned"] for s in exp["executionStats"]["executionStages"]["shards"]}
        assert len(per_shard) == N_SHARDS
        assert [name for name, n in per_shard.items() if n > 0] == [owner]
        assert per_shard[owner] == 1

    async def test_distribution_over_shards(self, svc):
        docs = [_episode(i) for i in range(60)]  # 60 різних show_id
        assert await svc.bulk_insert_episodes(docs) == 60
        counts = await _per_shard_counts(svc._collection)
        assert sum(counts.values()) == 60
        non_empty = [s for s, n in counts.items() if n > 0]
        assert len(non_empty) > 1, f"усі документи на одній шарді: {counts}"

    async def test_bulk_insert_idempotent(self, svc):
        docs = [_episode(i) for i in range(30)]
        assert await svc.bulk_insert_episodes(docs) == 30
        assert await svc.count_exact() == 30
        # Повтор батчу (як після збою завантажувача) — нічого не дублюється
        assert await svc.bulk_insert_episodes(docs) == 0
        assert await svc.bulk_insert_episodes(docs[:10] + [_episode(100)]) == 1
        assert await svc.count_exact() == 31

    async def test_majority_write_readable_from_secondary(self, svc):
        """Реплікація: w:majority запис -> читання з SECONDARY шарди-власника.

        Каузально-узгоджена сесія + readConcern majority гарантують, що
        secondary поверне щойно записаний документ (afterClusterTime).
        """
        from pymongo import ReadPreference
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern

        ep = _episode(7, show="show_0007")
        async with await svc._client.start_session(causal_consistency=True) as session:
            primary_coll = svc._collection.with_options(write_concern=WriteConcern(w="majority", j=True))
            await primary_coll.insert_one(dict(ep), session=session)

            sec_coll = svc._collection.with_options(
                read_preference=ReadPreference.SECONDARY,
                read_concern=ReadConcern("majority"),
            )
            doc = await sec_coll.find_one(
                {"show_id": "show_0007", "episode_id": ep["episode_id"]}, {"_id": 0}, session=session
            )
            assert doc is not None and doc["title"] == ep["title"]

            # explain з readPreference=secondary: запит обслуговує не-PRIMARY член шарди
            exp = await svc._db.command(
                {"explain": {"find": "episodes", "filter": {"show_id": "show_0007"}}, "verbosity": "queryPlanner"},
                read_preference=ReadPreference.SECONDARY,
                session=session,
            )
        shard = exp["queryPlanner"]["winningPlan"]["shards"][0]
        served = f"{shard['serverInfo']['host']}:{shard['serverInfo']['port']}"

        # Стан членів шарди з точки зору mongos (replica set monitor у connPoolStats)
        pool = await svc._client.admin.command("connPoolStats")
        rs_info = pool.get("replicaSets", {}).get(shard["shardName"], {})
        hosts = {h["addr"]: h for h in rs_info.get("hosts", [])}
        assert served in hosts, f"{served} не знайдено серед {list(hosts)}"
        assert hosts[served].get("secondary") is True, f"{served} не SECONDARY: {hosts[served]}"
        assert hosts[served].get("ismaster") is False
