"""Кеш пошуку (Redis) і деградація: HIT після MISS, інвалідація епохою,
Redis/ES недоступні → пошук працює, позитивний/негативний пошук."""

from __future__ import annotations

import uuid

import pytest

from app.models.search import SearchRequest
from tests.conftest import make_episode


async def _index(stubs, *docs):
    for d in docs:
        await stubs.mongo.bulk_insert_episodes([d])
        await stubs.elastic.bulk_index_episodes([d])


async def test_miss_then_hit(stubs):
    await _index(stubs, make_episode(1))
    r1 = await stubs.queries.search(SearchRequest(query="Машинне навчання"))
    assert r1.source == "elastic" and r1.total == 1
    assert r1.cache_key == "search:v0:машин навчан|||||1|20"
    assert r1.normalized_query == "машин навчан"
    assert not r1.degraded

    # інший порядок слів і відмінок — той самий ключ → HIT
    r2 = await stubs.queries.search(SearchRequest(query="навчання машинного"))
    assert r2.source == "redis"
    assert r2.cache_key == r1.cache_key
    assert r2.total == 1

    stats = await stubs.redis.get_stats()
    assert (stats.total_queries, stats.cache_hits, stats.cache_misses) == (2, 1, 1)


async def test_epoch_bump_invalidates(stubs):
    await _index(stubs, make_episode(1))
    req = SearchRequest(query="машинне навчання")
    assert (await stubs.queries.search(req)).total == 1
    assert (await stubs.queries.search(req)).source == "redis"

    # Новий запис через команду → епоха++ → MISS зі свіжим результатом
    from app.models.episode import EpisodeCreate

    ep = make_episode(2)
    ep.pop("transcript")
    await stubs.commands.create_episode(EpisodeCreate(**ep))
    r = await stubs.queries.search(req)
    assert r.source == "elastic"
    assert r.cache_epoch == 1
    assert r.total == 2


async def test_ingest_bump_is_rate_limited(stubs, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "cache_epoch_interval_sec", 60.0)
    assert await stubs.commands.bump_epoch() == 1  # перший — одразу
    assert await stubs.commands.bump_epoch() is None  # далі — не частіше інтервалу
    await stubs.commands.flush_epoch()  # стоп генератора → примусовий bump відкладеного
    assert await stubs.redis.get_epoch() == 2


async def test_redis_down_search_still_works(stubs):
    await _index(stubs, make_episode(1))
    stubs.redis.down = True
    r = await stubs.queries.search(SearchRequest(query="машинне навчання"))
    assert r.total == 1
    assert r.source == "elastic"
    assert r.degraded is True
    stubs.redis.down = False
    # Після відновлення Redis — звичайний кеш
    r = await stubs.queries.search(SearchRequest(query="машинне навчання"))
    assert r.degraded is False


async def test_elastic_down_falls_back_to_mongo(stubs):
    await _index(stubs, make_episode(1))
    stubs.elastic.down = True
    r = await stubs.queries.search(SearchRequest(query="машинне"))
    assert r.source == "mongo-fallback"
    assert r.degraded is True
    assert r.total == 1
    # Деградований результат не кешується
    assert await stubs.redis.cache_keys_count() == 0


async def test_elastic_and_mongo_down_is_503_and_error_status(stubs):
    from app.core.errors import ComponentUnavailable

    stubs.elastic.down = True
    stubs.mongo.down = True
    with pytest.raises(ComponentUnavailable):
        await stubs.queries.search(SearchRequest(query="щось"))
    recent = await stubs.redis.get_recent_queries(5)
    assert recent[0]["status"] == "Помилка"


async def test_recent_queries_status(stubs):
    await _index(stubs, make_episode(1))
    await stubs.queries.search(SearchRequest(query="машинне", topic="ml"))
    await stubs.queries.search(SearchRequest(query="zzzнемаєтакого"))
    await stubs.queries.search(SearchRequest(query="машинне"), origin="shadow")
    user = await stubs.queries.recent_queries(10)
    assert [x["status"] for x in user] == ["Пусто", "Знайдено"]
    assert user[1]["filters"] == {"topic": "ml"}
    assert user[1]["normalized"] == "машин"
    assert all(x["origin"] == "user" for x in user)
    shadow = await stubs.queries.recent_queries(10, origin="shadow")
    assert len(shadow) == 1
    assert len(await stubs.queries.recent_queries(10, origin="all")) == 3


# ---------------------------------------------------------------------------
# Через HTTP API (позитивний / негативний тести пошуку)
# ---------------------------------------------------------------------------


async def test_api_search_positive_unique_marker(client, sample_episode):
    marker = f"zqmarker{uuid.uuid4().hex[:10]}"
    ep = {**sample_episode, "episode_id": f"ep_{marker}", "title": f"Епізод з маркером {marker}"}
    resp = await client.post("/api/episodes", json=ep)
    assert resp.status_code == 201

    resp = await client.post("/api/search", json={"query": marker})
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["hits"][0]["episode_id"] == ep["episode_id"]
    assert data["source"] == "elastic"
    assert "X-Response-Time" in resp.headers

    resp = await client.post("/api/search", json={"query": marker.upper()})
    assert resp.json()["source"] == "redis"

    recent = (await client.get("/api/search/recent?limit=5")).json()
    assert recent[0]["query"] == marker.upper() and recent[0]["status"] == "Знайдено"


async def test_api_search_negative_nonexistent_marker(client):
    marker = f"nonexistent{uuid.uuid4().hex}"
    resp = await client.post("/api/search", json={"query": marker})
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 0 and data["hits"] == []
    recent = (await client.get("/api/search/recent")).json()
    assert recent[0]["query"] == marker
    assert recent[0]["status"] == "Пусто"


async def test_api_search_invalid_page_is_422(client):
    resp = await client.post("/api/search", json={"query": "x", "page": 0})
    assert resp.status_code == 422


async def test_api_delete_propagates_to_search(client, sample_episode):
    marker = f"zqdel{uuid.uuid4().hex[:8]}"
    ep = {**sample_episode, "episode_id": f"ep_{marker}", "title": f"Видалення {marker}"}
    await client.post("/api/episodes", json=ep)
    assert (await client.post("/api/search", json={"query": marker})).json()["total"] == 1
    assert (await client.delete(f"/api/episodes/{ep['episode_id']}")).status_code == 204
    # епоха змінилась → MISS, а ES-документ теж видалено
    data = (await client.post("/api/search", json={"query": marker})).json()
    assert data["total"] == 0 and data["source"] == "elastic"


async def test_api_update_propagates_to_search(client, sample_episode):
    marker = f"zqupd{uuid.uuid4().hex[:8]}"
    ep = {**sample_episode, "episode_id": f"ep_{marker}"}
    await client.post("/api/episodes", json=ep)
    assert (await client.post("/api/search", json={"query": marker})).json()["total"] == 0
    resp = await client.put(f"/api/episodes/{ep['episode_id']}", json={"title": f"Новий заголовок {marker}"})
    assert resp.status_code == 200
    assert (await client.post("/api/search", json={"query": marker})).json()["total"] == 1


async def test_graph_cache_single_flight(stubs):
    """Cache stampede: 20 одночасних промахів → лише 1 запит до Neo4j, решта чекають його результат."""
    import asyncio

    calls = 0
    orig = stubs.neo4j.top_guests

    async def slow_top_guests(*a, **kw):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return await orig(*a, **kw)

    stubs.neo4j.top_guests = slow_top_guests
    results = await asyncio.gather(*(stubs.queries.top_guests(limit=7) for _ in range(20)))
    assert calls == 1
    assert all(r == results[0] for r in results)
    # Наступний виклик — з Redis, без Neo4j
    await stubs.queries.top_guests(limit=7)
    assert calls == 1


async def test_mongo_aggregations_cached_single_flight(stubs):
    """Агрегати MongoDB (вкладка «Аналітика») — той самий SWR-кеш: 10 одночасних запитів → 1 агрегація."""
    import asyncio

    calls = 0
    orig = stubs.mongo.count_by_topic

    async def slow_count(*a, **kw):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return await orig(*a, **kw)

    stubs.mongo.count_by_topic = slow_count
    results = await asyncio.gather(*(stubs.queries.count_by_topic() for _ in range(10)))
    assert calls == 1 and all(r == results[0] for r in results)
    await stubs.queries.count_by_topic()
    assert calls == 1


async def test_swr_cached_any_loader(stubs):
    """swr_cached приймає будь-яке джерело (map-reduce, explain): друге звернення — з Redis."""
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return {"metric": "topics", "rows": [1, 2, 3]}

    a = await stubs.queries.swr_cached("analytics:test", loader)
    b = await stubs.queries.swr_cached("analytics:test", loader)
    assert a == b == {"metric": "topics", "rows": [1, 2, 3]} and calls == 1


def test_neo4j_transient_error_is_unavailable():
    """MemoryPoolOutOfMemoryError (TransientError) → 503, а не 500."""
    pytest.importorskip("neo4j")
    from neo4j.exceptions import TransientError

    from app.core.errors import classify_unavailable

    assert classify_unavailable(TransientError("Neo.TransientError.General.MemoryPoolOutOfMemoryError")) == "neo4j"


async def test_graph_cache_stale_while_revalidate(stubs, monkeypatch):
    """Застаріле значення віддається одразу (без очікування Neo4j), оновлення — у фоні."""
    import asyncio

    from app.application import queries as Q

    calls = 0
    orig = stubs.neo4j.top_guests

    async def slow_top_guests(*a, **kw):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.2)
        return await orig(*a, **kw)

    stubs.neo4j.top_guests = slow_top_guests
    await stubs.queries.top_guests(limit=3)  # холодний старт: чекаємо Neo4j
    assert calls == 1
    monkeypatch.setattr(Q, "GRAPH_CACHE_TTL_SEC", 0)  # усе в кеші вважається застарілим
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await stubs.queries.top_guests(limit=3)
    assert loop.time() - t0 < 0.1  # віддали старе, не чекаючи 0,2 с
    await asyncio.sleep(0.3)  # фонове оновлення завершилось
    assert calls == 2
