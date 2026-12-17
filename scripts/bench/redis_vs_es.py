#!/usr/bin/env python3
"""Redis-кеш vs Elasticsearch vs MongoDB: латентність і пропускна здатність одного запиту.

Частини (--parts, за замовчуванням усі):
  api        — через API: перший запит нового пошуку (MISS → ES), потім 50 повторів (HIT → Redis);
               --queries різних запитів (10) → p50/p95 для api_miss та api_hit (клієнт і took_ms бекенду).
  direct     — мікробенчмарки В ОБХІД API, по --iterations (500) послідовних викликів:
               redis GET закешованого ключа (redis-py → localhost:6379),
               ES _search того самого запиту (aiohttp → localhost:9200) — same і varied запити,
               Mongo find_one за episode_id (motor → localhost:27017).
  throughput — максимальна пропускна здатність (ops/s) кожного шляху при --concurrency (32)
               паралельних клієнтах протягом --throughput-seconds (5): «практичний максимум»
               проти «теоретичного» = concurrency × 1000 / p50 (ідеальне масштабування з
               одиночної латентності). Дані для «воронки» пропускної здатності.
  refresh    — «30 с при 500 зап/с → кеш оновлюється»: генератор на --refresh-speed (500) на
               --refresh-seconds (30), той самий запит щосекунди; логуються source (redis/elastic),
               total, cache_epoch → видно HIT…MISS (bump епохи)…HIT і зростання total.

Вихід: redis_vs_es.csv (p50/p95 по шляхах), redis_vs_es_throughput.csv,
       cache_refresh_<speed>.csv, redis_vs_es.json.

Приклад:  .venv/bin/python scripts/bench/redis_vs_es.py
          .venv/bin/python scripts/bench/redis_vs_es.py --parts refresh --refresh-speed 2000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time

import common as C


def es_query_body(q: str) -> dict:
    """Повторює запит бекенду (backend/app/services/elasticsearch_service.py, ElasticService.search):
    fuzzy multi_match лише по коротких полях + точний match по транскрипції (operator AND),
    підсвічування окремим точним highlight_query, фасети, track_total_hits ≤ 10 000."""
    return {
        "size": 20,
        "query": {"bool": {
            "should": [
                {"multi_match": {"query": q, "fields": ["title^3", "description^2", "show_title", "guest_names"],
                                 "fuzziness": "AUTO", "prefix_length": 2, "max_expansions": 20,
                                 "operator": "and"}},
                {"match": {"transcript": {"query": q, "operator": "and"}}},
            ],
            "minimum_should_match": 1,
            "filter": [],
        }},
        "highlight": {
            "highlight_query": {"multi_match": {"query": q, "fields": ["title", "description", "transcript"]}},
            "fields": {"title": {}, "description": {"fragment_size": 150},
                       "transcript": {"fragment_size": 200, "number_of_fragments": 2}},
        },
        "aggs": {"topics": {"terms": {"field": "topics"}}, "years": {"terms": {"field": "year"}}},
        "_source": ["episode_id", "show_title", "title", "topics", "published", "duration_sec"],
        "track_total_hits": 10000,
    }


def lat_row(path: str, lat: list[float], errors: int = 0, **extra) -> dict:
    st = C.LatencyStats.of(lat, errors)
    return {"path": path, "n": st.count, "errors": errors, "p50_ms": st.p50, "p95_ms": st.p95,
            "p99_ms": st.p99, "mean_ms": st.mean, "max_ms": st.max, **extra}


async def fresh_miss_query(ctl, qpool: C.QueryPool, tries: int = 20):
    """Новий запит, перший виклик якого справді йде в ES (source != redis)."""
    for _ in range(tries):
        q = qpool.fresh()
        r = await C.call(ctl, "POST", "/search", json_body={"query": q, "page": 1, "page_size": 20})
        if r.ok and (r.data or {}).get("source") != "redis":
            return q, r
    return None, None


async def part_api(args, ctl, qpool, out: dict) -> list[dict]:
    miss_c, miss_srv, hit_c, hit_srv = [], [], [], []
    hit_sources: dict[str, int] = {}
    errors = 0
    keys = []
    n_q = 3 if args.quick else args.queries
    reps = 10 if args.quick else args.repeats
    for qi in range(n_q):
        q, r = await fresh_miss_query(ctl, qpool)
        if not q:
            errors += 1
            continue
        miss_c.append(r.ms)
        if r.data.get("took_ms") is not None:
            miss_srv.append(r.data["took_ms"])
        keys.append({"query": q, "cache_key": r.data.get("cache_key"), "total": r.data.get("total")})
        for _ in range(reps):
            h = await C.call(ctl, "POST", "/search", json_body={"query": q, "page": 1, "page_size": 20})
            if not h.ok:
                errors += 1
                continue
            src = h.data.get("source", "?")
            hit_sources[src] = hit_sources.get(src, 0) + 1
            if src == "redis":
                hit_c.append(h.ms)
                if h.data.get("took_ms") is not None:
                    hit_srv.append(h.data["took_ms"])
        C.log(f"  запит {qi + 1}/{n_q} «{q}»: MISS {r.ms:.1f} мс; HIT p50 "
              f"{C.percentile(hit_c[-reps:], 50) or float('nan'):.2f} мс")
    out["api_keys"] = keys
    out["api_repeat_sources"] = hit_sources
    return [
        lat_row("API /search MISS → ES", miss_c, errors, layer="client"),
        lat_row("API /search HIT → Redis", hit_c, 0, layer="client"),
        lat_row("API /search MISS → ES", miss_srv, 0, layer="server_took_ms"),
        lat_row("API /search HIT → Redis", hit_srv, 0, layer="server_took_ms"),
    ]


class Direct:
    """Прямі клієнти до БД. Кожен — опціональний (якщо недоступний, шлях пропускається)."""

    def __init__(self, args):
        self.args = args
        self.redis = None
        self.es = None
        self.mongo = None
        self.coll = None
        self.cache_key = None
        self.ids: list[str] = []
        self.queries: list[str] = []

    async def open(self, keys: list[dict], ids: list[str], queries: list[str]) -> None:
        self.ids, self.queries = ids, queries
        try:
            import redis.asyncio as aioredis
            self.redis = aioredis.from_url(self.args.redis_url, socket_timeout=2)
            await self.redis.ping()
            for k in keys:
                if k.get("cache_key") and await self.redis.exists(k["cache_key"]):
                    self.cache_key = k["cache_key"]
                    break
            if not self.cache_key:
                # ключ бекенду не знайдено (інша схема/протух) — синтетичний ключ того ж розміру
                payload = json.dumps({"hits": [{"title": "x" * 200, "description": "y" * 400}] * 20},
                                     ensure_ascii=False)
                self.cache_key = "bench:redis_vs_es:payload"
                await self.redis.set(self.cache_key, payload, ex=600)
                C.log("  redis: ключ кешу бекенду не знайдено → синтетичний bench:redis_vs_es:payload (~13 КБ)")
        except Exception as e:  # noqa: BLE001
            C.log(f"  redis недоступний ({str(e)[:120]}) — пропускаю")
            if self.redis:
                try:
                    await self.redis.aclose()
                except Exception:  # noqa: BLE001
                    pass
            self.redis = None
        try:
            self.es = C.make_client(self.args.es_url, timeout=10, max_conn=200)
            r = await C.call(self.es, "GET", f"/{C.ES_INDEX}/_count", timeout=5)
            if not r.ok:
                raise RuntimeError(r.error or f"HTTP {r.status}")
        except Exception as e:  # noqa: BLE001
            C.log(f"  elasticsearch недоступний ({str(e)[:120]}) — пропускаю")
            if self.es:
                await self.es.aclose()
            self.es = None
        try:
            from motor.motor_asyncio import AsyncIOMotorClient
            self.mongo = AsyncIOMotorClient(self.args.mongo_uri, serverSelectionTimeoutMS=3000, maxPoolSize=200)
            self.coll = self.mongo[C.MONGO_DB][C.MONGO_COLL]
            await self.mongo.admin.command("ping")
            if not self.ids:
                self.ids = [d["episode_id"] async for d in self.coll.find({}, {"episode_id": 1}).limit(500)]
        except Exception as e:  # noqa: BLE001
            C.log(f"  mongodb недоступний ({str(e)[:120]}) — пропускаю")
            if self.mongo:
                self.mongo.close()
            self.mongo = None

    def ops(self) -> dict:
        rng = random.Random(7)
        ops = {}
        if self.redis:
            async def redis_get():
                v = await self.redis.get(self.cache_key)
                return v is not None
            ops["redis GET"] = redis_get
        if self.es and self.queries:
            q0 = self.queries[0]

            async def es_same():
                r = await C.call(self.es, "POST", f"/{C.ES_INDEX}/_search", json_body=es_query_body(q0))
                return r.ok

            async def es_varied():
                r = await C.call(self.es, "POST", f"/{C.ES_INDEX}/_search",
                                 json_body=es_query_body(rng.choice(self.queries)))
                return r.ok
            ops["ES _search (той самий)"] = es_same
            ops["ES _search (різні)"] = es_varied
        if self.mongo and self.ids:
            async def mongo_find():
                await self.coll.find_one({"episode_id": rng.choice(self.ids)})
                return True  # латентність індексного пошуку; «не знайдено» — теж валідна відповідь
            ops["Mongo find_one(id)"] = mongo_find
        return ops

    async def close(self) -> None:
        if self.redis:
            await self.redis.aclose()
        if self.es:
            await self.es.aclose()
        if self.mongo:
            self.mongo.close()


async def time_op(fn, iterations: int) -> tuple[list[float], int]:
    lat, err = [], 0
    for _ in range(iterations):
        t = C.now()
        try:
            ok = await fn()
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            lat.append((C.now() - t) * 1000)
        else:
            err += 1
    return lat, err


async def throughput(fn, concurrency: int, seconds: float) -> tuple[int, int, float]:
    done = err = 0
    t_end = C.now() + seconds

    async def worker():
        nonlocal done, err
        while C.now() < t_end:
            try:
                ok = await fn()
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                done += 1
            else:
                err += 1
    t0 = C.now()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return done, err, C.now() - t0


async def part_refresh(args, ctl, qpool) -> list[dict]:
    speed, dur = args.refresh_speed, args.refresh_seconds
    pre, post = args.refresh_pre, args.refresh_post
    if args.quick:
        dur, pre, post = min(dur, 15), min(pre, 3), min(post, 3)
    q = args.refresh_query or qpool.fresh()
    C.log(f"refresh: запит «{q}», {pre} с без запису → {dur} с при {speed} зап/с → {post} с після")
    await C.gen_stop(ctl)
    rows: list[dict] = []
    t0 = C.now()
    phases = [("before", pre), ("writing", dur), ("after", post)]
    for phase, secs in phases:
        if phase == "writing":
            await C.gen_start(ctl, speed)
        elif phase == "after":
            await C.gen_stop(ctl)
        tp = C.now()
        while C.now() - tp < secs:
            tick = C.now()
            r, m = await asyncio.gather(
                C.call(ctl, "POST", "/search", json_body={"query": q, "page": 1, "page_size": 20}),
                C.metrics_live(ctl, timeout=1.5))
            fm = C.flat_metrics(m)
            d = r.data if isinstance(r.data, dict) else {}
            rows.append({"t_sec": round(tick - t0, 2), "phase": phase, "status": r.status,
                         "source": d.get("source"), "total": d.get("total"), "cache_epoch": d.get("cache_epoch"),
                         "latency_ms": C.rnd(r.ms), "took_ms": d.get("took_ms"),
                         "total_written": fm.get("total_written"), "write_rps": fm.get("write_rps"),
                         "metrics_epoch": fm.get("cache_epoch")})
            await asyncio.sleep(max(0.0, args.refresh_interval - (C.now() - tick)))
    await C.gen_stop(ctl)
    hits = sum(1 for r in rows if r["source"] == "redis")
    misses = len(rows) - hits
    totals = [r["total"] for r in rows if r["total"] is not None]
    C.log(f"refresh: {hits} HIT / {misses} MISS; total {totals[0] if totals else '?'} → "
          f"{totals[-1] if totals else '?'}; епохи {sorted({r['cache_epoch'] for r in rows if r['cache_epoch'] is not None})[:20]}")
    return rows


async def main(args) -> int:
    parts = set(C.parse_list(args.parts, str))
    if args.no_direct:
        parts -= {"direct", "throughput"}
    ctl = C.make_client(args.base, timeout=15, max_conn=200)
    await C.check_api(ctl)
    qpool = C.QueryPool(C.load_vocabulary(), repeat_ratio=0, seed=args.seed)
    out: dict = {"env": C.env_info(args)}
    lat_rows: list[dict] = []
    tp_rows: list[dict] = []

    st = await C.gen_status(ctl)
    if st.get("running") and ({"api", "direct", "throughput"} & parts):
        C.log("генератор працює — зупиняю (інакше bump епохи кешу заважатиме HIT)")
        await C.gen_stop(ctl)
        await C.wait_generator_stopped(ctl, 60)

    if "api" in parts:
        C.log("== API: MISS vs HIT ==")
        lat_rows += await part_api(args, ctl, qpool, out)

    if {"direct", "throughput"} & parts:
        C.log("== прямі виклики БД ==")
        eps = await C.sample_episode_ids(ctl, n=300)
        queries = [k["query"] for k in out.get("api_keys", [])] + [qpool.fresh() for _ in range(200)]
        d = Direct(args)
        await d.open(out.get("api_keys", []), [e["episode_id"] for e in eps], queries)
        ops = d.ops()
        its = 50 if args.quick else args.iterations
        if "direct" in parts:
            for name, fn in ops.items():
                await time_op(fn, 10)  # прогрів
                lat, err = await time_op(fn, its)
                lat_rows.append(lat_row(name, lat, err, layer="direct"))
                C.log(f"  {name}: p50 {C.percentile(lat, 50) or 0:.2f} мс, p95 {C.percentile(lat, 95) or 0:.2f} мс")
        if "throughput" in parts:
            secs = 2 if args.quick else args.throughput_seconds
            conc = args.concurrency
            # шляхи через API
            hit_q = (out.get("api_keys") or [{"query": qpool.fresh()}])[0]["query"]
            await C.call(ctl, "POST", "/search", json_body={"query": hit_q, "page": 1, "page_size": 20})

            async def api_hit():
                r = await C.call(ctl, "POST", "/search", json_body={"query": hit_q, "page": 1, "page_size": 20})
                return r.ok

            async def api_miss():
                r = await C.call(ctl, "POST", "/search", json_body={"query": qpool.fresh(), "page": 1,
                                                                    "page_size": 20})
                return r.ok
            api_ops = {"API /search HIT → Redis": api_hit, "API /search MISS → ES": api_miss}
            for name, fn in {**ops, **api_ops}.items():
                lat1, _ = await time_op(fn, 30)
                p50 = C.percentile(lat1, 50)
                done, err, el = await throughput(fn, conc, secs)
                practical = done / el if el else 0
                theo1 = 1000 / p50 if p50 else None
                tp_rows.append({"path": name, "concurrency": conc, "seconds": round(el, 2), "ops": done,
                                "errors": err, "practical_ops_s": C.rnd(practical, 1),
                                "single_p50_ms": C.rnd(p50, 3), "theoretical_1conn_ops_s": C.rnd(theo1, 1),
                                "theoretical_ops_s": C.rnd(theo1 * conc, 1) if theo1 else None,
                                "efficiency": C.rnd(practical / (theo1 * conc), 3) if theo1 else None})
                C.log(f"  {name}: {practical:.0f} ops/s (теор. {theo1 * conc if theo1 else 0:.0f})")
        await d.close()

    refresh_rows = []
    if "refresh" in parts:
        C.log("== оновлення кешу під час запису ==")
        refresh_rows = await part_refresh(args, ctl, qpool)

    if lat_rows:
        C.write_csv(f"{args.prefix}redis_vs_es.csv", lat_rows, args.out_dir)
        C.print_table(lat_rows, ["path", "layer", "n", "errors", "p50_ms", "p95_ms", "p99_ms"],
                      title="латентність (мс)")
    if tp_rows:
        C.write_csv(f"{args.prefix}redis_vs_es_throughput.csv", tp_rows, args.out_dir)
        C.print_table(tp_rows, ["path", "concurrency", "practical_ops_s", "theoretical_ops_s", "efficiency",
                                "errors"], title="пропускна здатність (ops/s)")
    if refresh_rows:
        C.write_csv(f"{args.prefix}cache_refresh_{args.refresh_speed}.csv", refresh_rows, args.out_dir)
    out.update({"latency": lat_rows, "throughput": tp_rows,
                "refresh_summary": {
                    "speed": args.refresh_speed,
                    "hits": sum(1 for r in refresh_rows if r["source"] == "redis"),
                    "misses": sum(1 for r in refresh_rows if r["source"] not in (None, "redis")),
                    "epochs": sorted({r["cache_epoch"] for r in refresh_rows if r["cache_epoch"] is not None}),
                } if refresh_rows else None})
    C.write_json(f"{args.prefix}redis_vs_es.json", out, args.out_dir)
    await ctl.aclose()
    return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    C.add_common_args(ap)
    ap.add_argument("--parts", default="api,direct,throughput,refresh")
    ap.add_argument("--no-direct", action="store_true", help="не звертатися до БД напряму (лише API)")
    ap.add_argument("--queries", type=int, default=10, help="скільки різних запитів для api_miss")
    ap.add_argument("--repeats", type=int, default=50, help="повторів кожного запиту (api_hit)")
    ap.add_argument("--iterations", type=int, default=500, help="ітерацій прямих мікробенчмарків")
    ap.add_argument("--concurrency", type=int, default=32)
    ap.add_argument("--throughput-seconds", type=float, default=5.0)
    ap.add_argument("--redis-url", default=C.DEFAULT_REDIS)
    ap.add_argument("--es-url", default=C.DEFAULT_ES)
    ap.add_argument("--mongo-uri", default=C.DEFAULT_MONGO)
    ap.add_argument("--refresh-speed", type=int, default=500)
    ap.add_argument("--refresh-seconds", type=float, default=30.0)
    ap.add_argument("--refresh-pre", type=float, default=5.0)
    ap.add_argument("--refresh-post", type=float, default=10.0)
    ap.add_argument("--refresh-interval", type=float, default=1.0)
    ap.add_argument("--refresh-query", default=None)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--prefix", default="")
    return ap.parse_args(argv)


if __name__ == "__main__":
    t = time.time()
    rc = C.run(main(parse_args()))
    C.log(f"готово за {time.time() - t:.0f} с")
    sys.exit(rc)
