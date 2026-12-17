"""Операційні ендпоінти: метрики, тіньовий читач, health/deep, outbox/resync, 503."""

from __future__ import annotations

import asyncio

import pytest

from app.loader.shadow_reader import ShadowReader, Vocabulary


async def test_metrics_live_shape(client):
    await client.post("/api/search", json={"query": "щось"})
    resp = await client.get("/api/metrics/live")
    assert resp.status_code == 200
    m = resp.json()
    assert set(m) >= {"ts", "write", "read", "shadow", "cache", "process", "series"}
    w = m["write"]
    assert set(w) >= {"running", "target_rps", "actual_rps", "total_written", "per_db", "paused_reason", "outbox"}
    assert set(w["per_db"]) == {"mongo", "elastic", "neo4j"}
    assert set(w["per_db"]["mongo"]) >= {"rps", "batch_ms", "errors"}
    assert set(w["outbox"]) >= {"elastic", "neo4j", "needs_resync"}
    r = m["read"]
    assert set(r) >= {"rps", "p50_ms", "p95_ms", "p99_ms", "errors", "by_source"}
    assert set(r["by_source"]) == {"redis", "elastic", "mongo", "neo4j"}
    assert set(r["by_source"]["redis"]) >= {"count", "p50_ms", "p95_ms"}
    assert set(m["shadow"]) >= {"running", "target_rps", "actual_rps", "repeat_ratio", "actual_repeat_ratio"}
    assert set(m["cache"]) >= {"hits", "misses", "hit_rate", "keys", "epoch"}
    assert set(m["process"]) >= {"cpu_percent", "rss_mb"}
    assert len(m["series"]) == 120
    pt = m["series"][-1]
    assert set(pt) >= {"ts", "write_rps", "mongo_rps", "elastic_rps", "neo4j_rps", "read_rps", "p50_ms", "p95_ms",
                       "cache_hit_rate", "redis_p50_ms", "elastic_p50_ms", "mongo_p50_ms", "neo4j_p50_ms", "errors"}
    assert m["series"][0]["ts"] < m["series"][-1]["ts"]


async def test_response_time_header(client):
    resp = await client.get("/api/health")
    assert float(resp.headers["X-Response-Time"]) >= 0


async def test_generator_status_contract(client):
    resp = await client.get("/api/generator/status")
    data = resp.json()
    assert set(data) >= {"running", "speed", "total_loaded", "error", "offset", "cycle", "paused_reason"}


async def test_generator_speed_clamped(client):
    assert (await client.post("/api/generator/speed", json={"speed": 99999})).json()["speed"] == 5000
    assert (await client.post("/api/generator/speed", json={"speed": 1})).json()["speed"] == 10
    assert (await client.get("/api/generator/speed")).json()["speed"] == 10


async def test_shadow_api_start_stop(client):
    resp = await client.get("/api/shadow")
    data = resp.json()
    assert set(data) >= {"running", "rps", "repeat_ratio", "mix"}
    assert data["mix"] == {"search": 0.5, "episode": 0.2, "list": 0.15, "graph": 0.15}

    resp = await client.post("/api/shadow", json={"rps": 1000, "repeat_ratio": 0.9})
    data = resp.json()
    assert data["rps"] == 200 and data["repeat_ratio"] == 0.2 and data["running"] is True
    await asyncio.sleep(0.3)
    resp = await client.post("/api/shadow", json={"rps": 0})
    data = resp.json()
    assert data["running"] is False and data["rps"] == 0
    assert data["ops"] + data["errors"] + data["dropped"] > 0


async def test_shadow_repeat_ratio_bounded(stubs):
    sr = ShadowReader(stubs.queries, stubs.provider)
    sr.vocab = Vocabulary()
    sr.vocab.episode_ids = [f"ep_{i}" for i in range(5000)]
    sr.vocab.person_ids = [f"p_{i}" for i in range(800)]
    sr.vocab.show_ids = [f"show_{i}" for i in range(200)]
    sr.repeat_ratio = 0.2
    for _ in range(3000):
        sr.next_op()
    assert 0.1 < sr.actual_repeat_ratio() <= 0.25
    kinds = {op[0] for op in sr._history}
    assert kinds == {"search", "episode", "list", "graph"}


async def test_shadow_counts_in_metrics_and_recent(stubs):
    from tests.conftest import make_episode

    await stubs.mongo.bulk_insert_episodes([make_episode(1)])
    await stubs.elastic.bulk_index_episodes([make_episode(1)])
    sr = ShadowReader(stubs.queries, stubs.provider)
    sr.vocab = Vocabulary()
    sr.vocab.episode_ids = ["ep_0000001"]
    sr.vocab.person_ids = ["p_00101"]
    sr.vocab.show_ids = ["show_0001", "show_0002"]
    await sr.configure(rps=100, repeat_ratio=0.1)
    await asyncio.sleep(0.5)
    await sr.configure(rps=0)
    assert sr.ops > 10
    assert await stubs.redis.get_recent_queries(5, origin="shadow")
    assert await stubs.redis.get_recent_queries(5, origin="user") == []


async def test_shadow_concurrency_is_bounded(stubs):
    from app.loader import shadow_reader as shr

    stubs.mongo.delay = stubs.elastic.delay = stubs.neo4j.delay = 1.0  # дуже повільні БД
    stubs.redis.down = True
    sr = ShadowReader(stubs.queries, stubs.provider)
    sr.vocab = Vocabulary()
    await sr.configure(rps=200)
    await asyncio.sleep(0.6)
    assert len(sr._inflight) <= shr.MAX_CONCURRENCY
    assert sr.dropped > 0
    await sr.stop()
    assert len(sr._inflight) == 0


async def test_health_deep(client):
    resp = await client.get("/api/health/deep")
    data = resp.json()
    assert data["overall"] == "ok"
    assert set(data["components"]) == {"mongo", "elastic", "neo4j", "redis"}
    assert data["components"]["elastic"] == {"up": True, "ping_ms": 0.01, "detail": "green"}


async def test_health_deep_degraded(stubs):
    stubs.neo4j.down = True
    data = await stubs.queries.health_deep()
    assert data["overall"] == "degraded"
    assert data["components"]["neo4j"]["up"] is False
    stubs.mongo.down = stubs.elastic.down = True
    assert (await stubs.queries.health_deep())["overall"] == "down"


async def test_admin_outbox_and_resync(client):
    resp = await client.get("/api/admin/outbox")
    data = resp.json()
    assert set(data) >= {"elastic", "neo4j", "reconciler_running", "max_size"}
    assert set(data["elastic"]) >= {"size", "needs_resync"}
    resp = await client.post("/api/admin/resync/elastic")
    assert resp.json()["status"] in ("started", "already_running")
    await asyncio.sleep(0.1)
    data = (await client.get("/api/admin/resync")).json()
    assert set(data["elastic"]) >= {"running", "done", "total", "error"}
    assert (await client.post("/api/admin/resync/redis")).status_code == 422


async def test_db_down_returns_503_with_component(client):
    from app.dependencies import registry

    neo = await registry.neo4j()
    neo.down = True
    try:
        resp = await client.get("/api/people/p_00002")
        assert resp.status_code == 503
        assert resp.json()["component"] == "neo4j"
        resp = await client.get("/api/graph/top-guests")
        assert resp.status_code == 503 and resp.json()["component"] == "neo4j"
    finally:
        neo.down = False


async def test_mongo_down_503_but_search_and_stats_survive(client, sample_episode):
    from app.dependencies import registry

    await client.post("/api/episodes", json=sample_episode)
    mongo = await registry.mongo()
    mongo.down = True
    try:
        assert (await client.get("/api/episodes")).status_code == 503
        assert (await client.get("/api/episodes")).json()["component"] == "mongo"
        assert (await client.post("/api/search", json={"query": "machine"})).status_code == 200
        stats = await client.get("/api/stats")
        assert stats.status_code == 200 and stats.json()["mongo_count"] == 0
        assert (await client.get("/api/metrics/live")).status_code == 200
    finally:
        mongo.down = False


async def test_lazy_startup_retry():
    """startup() падає → 503/ComponentUnavailable, застосунок живий; після backoff — повтор успішний."""
    from app import dependencies as deps
    from app.core.errors import ComponentUnavailable
    from app.services.stubs import Neo4jServiceStub

    attempts = {"n": 0}

    class Flaky(Neo4jServiceStub):
        async def startup(self):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ConnectionError("ще не піднявся")

    slot = deps.ServiceSlot("neo4j", Flaky)
    with pytest.raises(ComponentUnavailable):
        await slot.get()
    with pytest.raises(ComponentUnavailable):  # backoff — без нової спроби
        await slot.get()
    assert attempts["n"] == 1
    slot._next_attempt = 0  # backoff минув
    svc = await slot.get()
    assert isinstance(svc, Flaky) and slot.started
    assert attempts["n"] == 2
