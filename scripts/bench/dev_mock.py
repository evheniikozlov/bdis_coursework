#!/usr/bin/env python3
"""DEV-ONLY MOCK — НЕ реальна система. Фейковий API з правдоподібними (вигаданими) числами,
лише щоб перевірити, що бенч-скрипти та plot.py працюють без живого стеку.

Запуск:  .venv/bin/python scripts/bench/dev_mock.py   (слухає ТІЛЬКИ 127.0.0.1:8200)
Скрипти: --base http://localhost:8200/api --prefix mock_ [--out-dir report/data/mock]

Результати, отримані на цьому моку, НЕ можна використовувати у звіті.
"""

from __future__ import annotations

import asyncio
import random
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="BDIS bench DEV MOCK")
rng = random.Random(42)
T0 = time.time()

S = {
    "running": False, "speed": 100, "total": 0, "base_docs": 10000, "epoch": 1, "last_epoch_bump": 0.0,
    "run_started": None, "fatigue": 0.0,  # «втома» запису (росте під час роботи, спадає в паузі)
    "outbox": {"elastic": 0, "neo4j": 0}, "down": set(), "fault_t": {},
    "shadow": {"running": False, "rps": 0, "repeat_ratio": 0.2},
    "cache": {}, "hits": 0, "misses": 0, "rate_hist": [], "per_db": {"mongo": 0.0, "elastic": 0.0, "neo4j": 0.0},
    "reads": [],
}
WORKERS = asyncio.Semaphore(8)  # «ємність» бекенду
SERVERS = {
    "mongo-node-a": [("shard1RS", 27101), ("shard2RS", 27102), ("shard3RS", 27103)],
    "mongo-node-b": [("shard1RS", 27101), ("shard2RS", 27102), ("configRS", 27019)],
    "mongo-node-c": [("shard2RS", 27102), ("shard3RS", 27103), ("configRS", 27019)],
    "mongo-node-d": [("shard1RS", 27101), ("shard3RS", 27103), ("configRS", 27019)],
}
PRIM = {"shard1RS": "mongo-node-b", "shard2RS": "mongo-node-a", "shard3RS": "mongo-node-c",
        "configRS": "mongo-node-b"}


def node_down(n: str) -> bool:
    return f"bdis_mongo_node_{n[-1]}" in S["down"]


def primaries() -> dict:
    now = time.time()
    out = {}
    for rs, p in PRIM.items():
        members = [s for s, ms in SERVERS.items() if any(r == rs for r, _ in ms)]
        up = [m for m in members if not node_down(m)]
        if len(up) * 2 <= len(members):
            out[rs] = None
            continue
        if node_down(p):
            t = S["fault_t"].get(f"bdis_mongo_node_{p[-1]}", now)
            if now - t < 11:
                out[rs] = None
                continue
            PRIM[rs] = up[0]
        out[rs] = PRIM[rs]
    return out


def writable() -> bool:
    return all(v is not None for k, v in primaries().items() if k != "configRS")


async def ticker():
    last = time.time()
    while True:
        await asyncio.sleep(0.1)
        now = time.time()
        dt = now - last
        last = now
        if S["running"]:
            S["fatigue"] = min(0.35, S["fatigue"] + dt / 1500)
            cap = 2600 * (1 - S["fatigue"])
            rate = min(S["speed"], cap) * rng.uniform(0.95, 1.02) if writable() else 0
            n = int(rate * dt + rng.random())
            S["total"] += n
            S["per_db"]["mongo"] = rate
            for db, c in (("elastic", 3500), ("neo4j", 1900)):
                if f"bdis_{'elasticsearch' if db == 'elastic' else db}" in S["down"]:
                    S["outbox"][db] += n
                    S["per_db"][db] = 0
                else:
                    S["per_db"][db] = min(rate, c)
                    S["outbox"][db] += max(0, n - int(c * dt))
            if now - S["last_epoch_bump"] > 5:
                S["epoch"] += 1
                S["last_epoch_bump"] = now
        else:
            S["fatigue"] = max(0.0, S["fatigue"] - dt / 120)
            for db in S["per_db"]:
                S["per_db"][db] = 0.0
        for db, svc in (("elastic", "bdis_elasticsearch"), ("neo4j", "bdis_neo4j")):
            if svc not in S["down"] and S["outbox"][db] > 0 and (not S["running"] or S["per_db"][db] < 1900):
                S["outbox"][db] = max(0, S["outbox"][db] - int(3000 * dt))
        S["rate_hist"].append((now, S["total"]))
        S["rate_hist"] = [x for x in S["rate_hist"] if now - x[0] < 3]


@app.on_event("startup")
async def _start():
    asyncio.create_task(ticker())


@app.middleware("http")
async def timing(request: Request, call_next):
    t = time.perf_counter()
    resp = await call_next(request)
    ms = (time.perf_counter() - t) * 1000
    resp.headers["X-Response-Time"] = f"{ms:.2f}"
    if request.url.path.startswith("/api/") and request.url.path not in ("/api/metrics/live",):
        S["reads"].append((time.time(), ms, resp.status_code))
        S["reads"] = S["reads"][-5000:]
    return resp


async def work(ms: float):
    load = 1.0 + (0.3 if S["running"] and S["speed"] >= 500 else 0) + (0.7 if S["running"] and S["speed"] >= 2000 else 0)
    async with WORKERS:
        await asyncio.sleep(ms * load / 1000 * rng.uniform(0.7, 1.4))


@app.get("/api/health")
async def health():
    return {"status": "ok", "stubs": False, "mock": True}


@app.get("/api/health/deep")
async def health_deep():
    comps = {
        "mongo": {"up": writable(), "ping_ms": 1.2}, "elastic": {"up": "bdis_elasticsearch" not in S["down"]},
        "neo4j": {"up": "bdis_neo4j" not in S["down"]}, "redis": {"up": "bdis_redis" not in S["down"]},
    }
    return {"overall": "ok" if all(c["up"] for c in comps.values()) else "degraded", "components": comps}


@app.get("/api/episodes")
async def episodes(page: int = 1, page_size: int = 20, topic: str | None = None):
    await work(4)
    total = S["base_docs"] + S["total"]
    items = [{"episode_id": f"ep_{(page - 1) * page_size + i:07d}", "show_id": f"show_{i % 50:04d}",
              "show_title": "Подкаст", "title": "Епізод", "topics": ["ml"], "published": "2024-01-01",
              "duration_sec": 1800} for i in range(page_size)]
    return {"items": items, "total": total, "page": page, "page_size": page_size, "pages": total // page_size}


@app.get("/api/episodes/{eid}")
async def episode(eid: str):
    await work(3)
    return {"episode_id": eid, "show_id": "show_0001", "title": "Епізод"}


@app.post("/api/search")
async def search(req: dict):
    q = " ".join(sorted(str(req.get("query", "")).lower().split()))
    key = f"search:v{S['epoch']}:{q}|||||1|20"
    t = time.perf_counter()
    if "bdis_redis" not in S["down"] and key in S["cache"]:
        S["hits"] += 1
        await work(0.6)
        d = dict(S["cache"][key])
        d.update(source="redis", took_ms=round((time.perf_counter() - t) * 1000, 2))
        return d
    S["misses"] += 1
    if "bdis_elasticsearch" in S["down"]:
        await work(12)
        src, degraded = "mongo-fallback", True
    else:
        await work(18)
        src, degraded = "elastic", False
    d = {"hits": [], "total": 40 + (S["base_docs"] + S["total"]) // 300 + len(q) % 7, "page": 1, "page_size": 20,
         "facets": {}, "normalized_query": q, "cache_key": key, "cache_epoch": S["epoch"], "degraded": degraded}
    if "bdis_redis" not in S["down"]:
        S["cache"][key] = d
    return {**d, "source": src, "took_ms": round((time.perf_counter() - t) * 1000, 2)}


@app.get("/api/graph/top-guests")
async def top_guests(limit: int = 10):
    if "bdis_neo4j" in S["down"]:
        return JSONResponse({"detail": "neo4j down", "component": "neo4j"}, 503)
    await work(10)
    return []


@app.get("/api/recommendations/{kind}/{x}")
async def recs(kind: str, x: str):
    if "bdis_neo4j" in S["down"]:
        return JSONResponse({"detail": "neo4j down", "component": "neo4j"}, 503)
    await work(8)
    return []


@app.get("/api/stats")
async def stats():
    m = S["base_docs"] + S["total"]
    return {"total_records": m, "mongo_count": m, "elastic_count": m - S["outbox"]["elastic"],
            "neo4j_nodes": {"episodes": m - S["outbox"]["neo4j"], "persons": 800, "shows": 50},
            "generator": {"running": S["running"], "speed": S["speed"], "total_loaded": S["total"]}}


@app.post("/api/generator/speed")
async def set_speed(req: dict):
    S["speed"] = max(10, min(5000, int(req.get("speed", 100))))
    return {"speed": S["speed"]}


@app.post("/api/generator/start")
async def gstart():
    S["running"] = True
    return {"status": "started"}


@app.post("/api/generator/stop")
async def gstop():
    S["running"] = False
    return {"status": "stopped"}


@app.post("/api/generator/reset")
async def greset():
    S.update(total=0, base_docs=0)
    return {"status": "reset"}


@app.get("/api/generator/status")
async def gstatus():
    return {"running": S["running"], "speed": S["speed"], "total_loaded": S["total"], "error": None,
            "offset": S["total"] % 10000, "cycle": S["total"] // 10000,
            "paused_reason": None if writable() else "mongo: no primary"}


@app.get("/api/metrics/live")
async def metrics():
    now = time.time()
    h = S["rate_hist"]
    rps = (h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0]) if len(h) > 1 and h[-1][0] > h[0][0] else 0
    rd = [x for x in S["reads"] if now - x[0] < 5]
    lat = sorted(x[1] for x in rd)

    def p(q):
        return round(lat[int(q * (len(lat) - 1))], 2) if lat else None
    pdb = {db: {"rps": round(v, 1), "batch_ms": round(30 + v / 50 + rng.random() * 5, 1), "errors": 0}
           for db, v in S["per_db"].items()}
    tot = S["hits"] + S["misses"]
    return {"ts": now, "write": {"running": S["running"], "target_rps": S["speed"], "actual_rps": round(rps, 1),
                                 "total_written": S["total"], "per_db": pdb,
                                 "paused_reason": None if writable() else "mongo: no primary",
                                 "outbox": {**S["outbox"], "needs_resync": {"elastic": False, "neo4j": False}}},
            "read": {"rps": round(len(rd) / 5, 1), "p50_ms": p(0.5), "p95_ms": p(0.95), "p99_ms": p(0.99),
                     "errors": sum(1 for x in rd if x[2] >= 500), "by_source": {}},
            "shadow": {**S["shadow"], "actual_rps": S["shadow"]["rps"]},
            "cache": {"hits": S["hits"], "misses": S["misses"], "hit_rate": S["hits"] / tot if tot else 0,
                      "keys": len(S["cache"]), "epoch": S["epoch"]},
            "process": {"cpu_percent": min(100, 10 + rps / 40 + len(rd) / 10), "rss_mb": 180.0}, "series": []}


@app.get("/api/shadow")
async def shadow_get():
    return S["shadow"]


@app.post("/api/shadow")
async def shadow_set(req: dict):
    r = max(0, min(200, float(req.get("rps", 0))))
    S["shadow"].update(rps=r, running=r > 0, repeat_ratio=min(0.2, float(req.get("repeat_ratio", 0.2))))
    return S["shadow"]


@app.get("/api/cluster/topology")
async def topology():
    pr = primaries()
    servers = []
    for s, ms in SERVERS.items():
        d = node_down(s)
        servers.append({"name": s, "up": not d, "members": [
            {"rs": rs, "host": f"{s}:{port}", "state": "DOWN" if d else ("PRIMARY" if pr.get(rs) == s else "SECONDARY"),
             "health": 0 if d else 1, "lag_sec": 0.0 if not d else None} for rs, port in ms]})
    rss = []
    for rs in PRIM:
        port = {"shard1RS": 27101, "shard2RS": 27102, "shard3RS": 27103, "configRS": 27019}[rs]
        members = [s for s, ms in SERVERS.items() if any(r == rs for r, _ in ms)]
        up = sum(1 for m in members if not node_down(m))
        rss.append({"name": rs, "primary": f"{pr[rs]}:{port}" if pr[rs] else None, "members_up": up,
                    "members_total": 3, "has_majority": up >= 2, "writable": pr[rs] is not None})
    return {"ts": time.time(), "servers": servers, "replica_sets": rss, "mongos": [], "shards": [], "sharded": True}


@app.post("/api/analytics/shard-write-bench")
async def shard_bench(req: dict):
    n = int(req.get("n", 5000))
    t1 = n / (2400 * rng.uniform(0.9, 1.1))
    t3 = n / (3900 * rng.uniform(0.85, 1.1)) + 0.15
    await asyncio.sleep(min(t1 + t3, 3.0))
    a = n // 3 + rng.randint(-50, 50)
    b = n // 3 + rng.randint(-50, 50)
    return {"n": n, "single": {"collection": "bench_single", "shards": 1, "took_ms": t1 * 1000, "docs_per_sec": n / t1},
            "sharded": {"collection": "bench_sharded", "shards": 3, "took_ms": t3 * 1000, "docs_per_sec": n / t3},
            "speedup": t1 / t3, "distribution": {"shard1RS": a, "shard2RS": b, "shard3RS": n - a - b}}


@app.get("/api/admin/outbox")
async def outbox():
    return {db: {"size": v, "needs_resync": False} for db, v in S["outbox"].items()}


@app.post("/api/__mock/fault")
async def fault(req: dict):
    tgt, act = req["target"], req["action"]
    if act in ("stop", "kill"):
        S["down"].add(tgt)
        S["fault_t"][tgt] = time.time()
        if tgt == "bdis_redis":
            S["cache"].clear()
    else:
        S["down"].discard(tgt)
    return {"down": sorted(S["down"])}


# --- імітація прямого Elasticsearch (для redis_vs_es.py --es-url http://localhost:8200) ---
@app.get("/podcasts_episodes/_count")
async def es_count():
    return {"count": S["base_docs"] + S["total"] - S["outbox"]["elastic"]}


@app.post("/podcasts_episodes/_refresh")
async def es_refresh():
    return {"_shards": {"total": 1}}


@app.post("/podcasts_episodes/_search")
async def es_search(req: dict):
    await work(9)
    return {"took": 8, "hits": {"total": {"value": 100}, "hits": []}}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8200, log_level="warning")
