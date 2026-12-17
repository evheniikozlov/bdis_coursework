#!/usr/bin/env python3
"""
Mock-бекенд для розробки та репетиції захисту UI (лише stdlib Python 3.9+).

Віддає статику з frontend/ і реалізує ВСІ ендпоінти з docs/API.md на вигаданих,
але правдоподібних і змінних у часі даних:
  * реальні епізоди з data_generation/test_output.jsonl (перші --docs рядків), якщо файл є;
  * генератор запису, тіньовий читач, кеш Redis з епохами, нормалізація запитів;
  * топологія MongoDB 4 сервери × 4 реплік-сети з імітацією failover (mongo-node-b
    періодично «падає» і повертається; вимикається --no-failover);
  * SSE-потік логів, рівні логерів на льоту, outbox/resync, map-reduce, explain, бенчмарк.

Запуск:  python3 frontend/dev/mock_server.py            → http://localhost:8100/
Керування деградацією (лише mock):
  GET /api/_mock/toggle?c=redis|elastic|neo4j|mongo     — увімкнути/вимкнути компонент
  GET /api/_mock/node?n=mongo-node-c                    — «вимкнути/увімкнути» сервер Mongo
  GET /api/_mock/state                                  — що зараз вимкнено
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import mimetypes
import os
import random
import re
import statistics
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

FRONTEND = Path(__file__).resolve().parents[1]
REPO = FRONTEND.parent
DEFAULT_DATA = REPO / "data_generation" / "test_output.jsonl"

LOCK = threading.RLock()
T0 = time.time()
RNG = random.Random(42)


_TL = threading.local()


def delay(sec: float):
    """Імітація затримки БД: накопичується і виконується ПІСЛЯ звільнення LOCK."""
    _TL.delay = getattr(_TL, "delay", 0.0) + max(0.0, sec)


class HttpError(Exception):
    def __init__(self, status: int, detail: str, component: str | None = None):
        super().__init__(detail)
        self.status, self.detail, self.component = status, detail, component


# =============================================================================
# Дані
# =============================================================================
TOPICS = ["ml", "startups", "history", "science", "cinema"]


def synth_episodes(n: int) -> list[dict]:
    first = ["Олена", "Андрій", "Юлія", "Ігор", "Дарина", "Василь", "Марія", "Тарас", "Ірина", "Богдан", "Софія", "Назар"]
    last = ["Коваленко", "Ткачук", "Олійник", "Бондаренко", "Шевченко", "Мельник", "Кравчук", "Савчук", "Лисенко", "Гончар"]
    people = [(f"p_{i:05d}", f"{RNG.choice(first)} {RNG.choice(last)}") for i in range(200)]
    shows = [(f"show_{i:04d}", f"Подкаст «{w}»", RNG.sample(TOPICS, RNG.choice([1, 1, 2])), RNG.sample(people[:60], 2))
             for i, w in enumerate(["Команда", "Наука просто", "Стартап-кухня", "Кінокадр", "Минуле", "Нейромережі", "Код і кава", "Квант"] * 7)]
    words = {"ml": "машинне навчання нейромережі трансформери датасети модель", "startups": "стартап інвестиції раунд продукт команда ринок",
             "history": "історія імперія війна архів епоха", "science": "квантова механіка фізика експеримент наука", "cinema": "кіно режисер фільм сценарій кадр"}
    out = []
    for i in range(n):
        sid, stitle, stopics, hosts = RNG.choice(shows)
        guests = RNG.sample(people[60:], RNG.choice([0, 1, 1, 2]))
        t = stopics[0]
        y = RNG.choice([2023, 2024, 2025])
        desc = f"Говоримо про {words[t]}. " * 3
        out.append({
            "episode_id": f"ep_{i:07d}", "show_id": sid, "show_title": stitle, "title": f"Випуск {i}: {words[t].split()[0]} і {words[t].split()[-1]}",
            "description": desc, "topics": stopics, "host_ids": [h[0] for h in hosts], "host_names": [h[1] for h in hosts],
            "guest_ids": [g[0] for g in guests], "guest_names": [g[1] for g in guests],
            "published": f"{y}-{RNG.randint(1, 12):02d}-{RNG.randint(1, 28):02d}", "year": y, "duration_sec": RNG.randint(900, 9000),
            "transcript": f"[{hosts[0][1]}]: Вітаємо! Сьогодні {words[t]}.\n\n" + (f"[{guests[0][1]}]: {desc}" if guests else ""),
        })
    return out


def load_episodes(path: Path, limit: int) -> list[dict]:
    if not path.exists():
        print(f"[mock] {path} не знайдено — синтезую {limit} епізодів", file=sys.stderr)
        return synth_episodes(limit)
    eps = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if len(eps) >= limit:
                break
            try:
                d = json.loads(line)
            except ValueError:
                continue
            d.pop("language", None)
            if d.get("transcript") and len(d["transcript"]) > 6000:
                d["transcript"] = d["transcript"][:6000].rsplit(" ", 1)[0] + " …"
            eps.append(d)
    print(f"[mock] завантажено {len(eps)} епізодів з {path.name}", file=sys.stderr)
    return eps


class Store:
    def __init__(self, eps: list[dict]):
        self.eps = sorted(eps, key=lambda e: e["published"], reverse=True)
        self.by_id = {e["episode_id"]: e for e in self.eps}
        self.shows: dict[str, dict] = {}
        self.persons: dict[str, str] = {}
        self.guest_eps: dict[str, list[str]] = {}
        self.host_shows: dict[str, set] = {}
        self.ep_guests: dict[str, list[str]] = {}
        for e in self.eps:
            s = self.shows.setdefault(e["show_id"], {"show_id": e["show_id"], "show_title": e["show_title"], "topics": [], "host_ids": [], "host_names": [], "episodes": []})
            for t in e.get("topics", []):
                if t not in s["topics"]:
                    s["topics"].append(t)
            hnames = e.get("host_names") or []
            for i, h in enumerate(e.get("host_ids", [])):
                nm = hnames[i] if i < len(hnames) else h
                if h not in s["host_ids"]:
                    s["host_ids"].append(h)
                    s["host_names"].append(nm)
                self.persons.setdefault(h, nm)
                self.host_shows.setdefault(h, set()).add(e["show_id"])
            s["episodes"].append(e["episode_id"])
            gids = e.get("guest_ids") or []
            self.ep_guests[e["episode_id"]] = gids
            for i, g in enumerate(gids):
                nm = (e.get("guest_names") or [])[i] if i < len(e.get("guest_names") or []) else g
                self.persons.setdefault(g, nm)
                self.guest_eps.setdefault(g, []).append(e["episode_id"])
            e["_lc"] = (e["title"].lower(), (e.get("description") or "").lower(), (e.get("transcript") or "").lower())
        self.shard_of = {sid: int(hashlib.md5(sid.encode()).hexdigest(), 16) % 3 for sid in self.shows}


# =============================================================================
# Стан системи
# =============================================================================
class State:
    def __init__(self, store: Store, failover: bool):
        self.store = store
        self.failover = failover
        self.forced_down: set[str] = set()       # компоненти: redis/elastic/neo4j/mongo
        self.forced_nodes: set[str] = set()      # сервери mongo-node-x
        # генератор
        self.gen_running = False
        self.gen_speed = 100
        self.total_loaded = 0
        self.gen_error = None
        self.corpus_size = 250_000
        # тіньовий читач
        self.shadow_rps = 0
        self.shadow_repeat = 0.2
        self.shadow_mix = {"search": 0.5, "episode": 0.2, "list": 0.15, "graph": 0.15}
        self.shadow_actual = 0.0
        self.shadow_actual_rep = 0.0
        self.shadow_pool: deque[str] = deque(maxlen=40)
        # кеш
        self.epoch = 1
        self.cache: dict[str, dict] = {}
        self.hits = 0
        self.misses = 0
        self.last_epoch_bump = time.time()
        # outbox
        self.outbox = {"elastic": 0, "neo4j": 0}
        self.max_outbox = 200_000
        self.needs_resync = {"elastic": False, "neo4j": False}
        self.resync = {k: {"running": False, "done": 0, "total": 0, "error": None} for k in ("elastic", "neo4j")}
        # метрики
        self.samples: deque = deque()        # (ts, source, ms, ok)
        self.series: deque = deque(maxlen=120)
        self.cur = {}
        self.errors_read = 0
        self.per_db_errors = {"mongo": 0, "elastic": 0, "neo4j": 0}
        self.recent: deque = deque(maxlen=300)
        # логи
        self.logs: deque = deque(maxlen=4000)
        self.log_seq = 0
        self.log_cond = threading.Condition(LOCK)
        self.levels = {"root": "INFO", "loggers": {
            "app.loader": "INFO", "app.search": "INFO", "app.shadow": "INFO", "app.cluster": "INFO",
            "app.services.mongodb_service": "INFO", "app.services.elasticsearch_service": "INFO",
            "app.services.neo4j_service": "INFO", "app.services.redis_service": "INFO", "uvicorn.access": "WARNING"}}
        self.prev_topo_sig = None

    # ---------------------------------------------------------------- логи
    LV = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

    def log(self, level: str, logger: str, msg: str):
        eff = self.levels["loggers"].get(logger, self.levels["root"])
        if self.LV[level] < self.LV.get(eff, 20):
            return
        with self.log_cond:
            self.log_seq += 1
            self.logs.append((self.log_seq, {"ts": round(time.time(), 3), "level": level, "logger": logger, "message": msg}))
            self.log_cond.notify_all()

    # ---------------------------------------------------------------- доступність
    def comp_up(self, c: str) -> bool:
        if c == "mongo":
            return "mongo" not in self.forced_down and any(rs["writable"] or rs["members_up"] for rs in self.topology()["replica_sets"])
        return c not in self.forced_down

    def require(self, c: str):
        if not self.comp_up(c):
            names = {"mongo": "MongoDB", "elastic": "Elasticsearch", "neo4j": "Neo4j", "redis": "Redis"}
            raise HttpError(503, f"{names[c]} недоступний", c)

    # ---------------------------------------------------------------- топологія
    LAYOUT = {  # rs → (port, [сервери], default primary, priority-лідер)
        "shard1RS": (27101, ["a", "b", "c"], "b"),
        "shard2RS": (27102, ["b", "c", "d"], "c"),
        "shard3RS": (27103, ["c", "d", "a"], "d"),
        "configRS": (27019, ["d", "a", "b"], "a"),
    }

    def node_phase(self, now: float):
        """Сценарій автo-failover: цикл 70 с, mongo-node-b падає на 25-й секунді."""
        if not self.failover:
            return None
        p = (now - T0) % 70
        return p

    def topology(self, now: float | None = None) -> dict:
        now = now or time.time()
        p = self.node_phase(now)
        down = set(self.forced_nodes)
        recovering = set()
        no_primary_rs = set()
        if p is not None:
            if 25 <= p < 50:
                down.add("mongo-node-b")
            elif 50 <= p < 55:
                recovering.add("mongo-node-b")
        servers = {f"mongo-node-{x}": [] for x in "abcd"}
        rsets = []
        for rs, (port, nodes, pref) in self.LAYOUT.items():
            hosts = [f"mongo-node-{x}" for x in nodes]
            up_hosts = [h for h in hosts if h not in down]
            healthy = [h for h in up_hosts if h not in recovering]
            primary = None
            if len(up_hosts) >= 2:
                pref_h = f"mongo-node-{pref}"
                if pref_h in healthy:
                    primary = pref_h
                else:
                    primary = sorted(h for h in healthy if h != pref_h)[0] if healthy else None
                # вікна виборів: після падіння PRIMARY (25..29 с) і при поверненні пріоритетного вузла (55..56.5 с)
                if p is not None and pref_h == "mongo-node-b" and (25 <= p < 29 or 55 <= p < 56.5):
                    primary = None
                    no_primary_rs.add(rs)
                if p is not None and pref_h == "mongo-node-b" and 50 <= p < 55:
                    primary = sorted(h for h in healthy if h != pref_h)[0]
            for h in hosts:
                if h in down:
                    st, health, lag = "DOWN", 0, None
                elif h in recovering:
                    st, health, lag = ("STARTUP2" if p is not None and p < 52 else "RECOVERING"), 1, round(max(0.0, 55 - (p or 55)) * 3.1, 1)
                elif h == primary:
                    st, health, lag = "PRIMARY", 1, 0.0
                else:
                    st, health, lag = "SECONDARY", 1, round(RNG.random() * 0.4, 2)
                uptime = int(now - T0 + 3600) if h != "mongo-node-b" or p is None else int((p - 50) if p >= 50 else (p + 20))
                servers[h].append({"rs": rs, "host": f"{h}:{port}", "state": st, "health": health, "lag_sec": lag,
                                   "uptime_sec": max(0, uptime), "priority": 2 if h == f"mongo-node-{pref}" else 1})
            rsets.append({"name": rs, "primary": f"{primary}:{port}" if primary else None, "members_up": len(up_hosts),
                          "members_total": 3, "has_majority": len(up_hosts) >= 2, "writable": primary is not None})
        docs = len(self.store.eps) + self.total_loaded
        fr = [0.331, 0.342, 0.327]
        shards = [{"shard": f"shard{i + 1}RS", "docs": int(docs * fr[i]), "size_mb": round(docs * fr[i] * 17.2 / 1024, 1),
                   "chunks": 2 + int(docs * fr[i]) // 4000} for i in range(3)]
        mongo_forced = "mongo" in self.forced_down
        return {
            "ts": round(now, 3),
            "servers": [{"name": n, "up": n not in down, "members": m} for n, m in servers.items()],
            "replica_sets": rsets,
            "mongos": [{"host": f"mongos-{i}:27017", "up": not mongo_forced, "ping_ms": None if mongo_forced else round(0.6 + RNG.random() * 0.8, 2)} for i in (1, 2)],
            "shards": shards, "sharded": True, "shard_key": {"show_id": "hashed"}, "balancer_running": False,
            "_no_primary": sorted(no_primary_rs),
        }

    # ---------------------------------------------------------------- пошук
    STOP = {"у", "в", "і", "й", "та", "з", "на", "про", "до", "the", "and", "of", "a", "що", "як", "для"}

    @classmethod
    def stems(cls, q: str) -> list[str]:
        toks = [t for t in re.findall(r"\w+", q.lower()) if t not in cls.STOP]
        return sorted({t[:5] if len(t) > 5 else t for t in toks})

    def do_search(self, req: dict, origin: str = "user") -> dict:
        t_start = time.perf_counter()
        q = str(req.get("query") or "")
        stems = self.stems(q)
        norm = " ".join(stems)
        topic, year = req.get("topic"), req.get("year")
        dmin, dmax = req.get("min_duration"), req.get("max_duration")
        page, size = max(1, int(req.get("page") or 1)), max(1, min(100, int(req.get("page_size") or 20)))
        key = f"search:v{self.epoch}:{norm}|{topic or ''}|{year or ''}|{dmin or ''}|{dmax or ''}|{page}|{size}"
        redis_up, es_up = self.comp_up("redis"), self.comp_up("elastic")
        if not es_up and not self.comp_up("mongo"):
            raise HttpError(503, "Elasticsearch і MongoDB недоступні", "elastic")

        if redis_up and key in self.cache:
            resp = dict(self.cache[key])
            took = round(0.35 + RNG.random() * 0.9, 2)
            delay(took / 1000)
            resp.update(source="redis", took_ms=took, degraded=not es_up)
            self.hits += 1
            self.record("redis", took)
        else:
            if redis_up:
                self.misses += 1
            resp = self._search_compute(stems, topic, year, dmin, dmax, page, size, es_up)
            took = (18 + RNG.random() * 30 + self.gen_speed / 400) if es_up else (45 + RNG.random() * 60)
            took = round(took + (time.perf_counter() - t_start) * 1000, 1)
            delay(min(0.08, took / 1000))
            resp.update(source="elastic" if es_up else "mongo-fallback", took_ms=took, degraded=not (es_up and redis_up))
            self.record("elastic" if es_up else "mongo", took)
            if redis_up and es_up:
                self.cache[key] = {k: v for k, v in resp.items() if k not in ("source", "took_ms", "degraded")}
        resp.update(normalized_query=norm, cache_key=key if redis_up else "", cache_epoch=self.epoch)
        status = "Знайдено" if resp["total"] else "Пусто"
        self.recent.appendleft({"query": q, "normalized": norm, "filters": {k: v for k, v in {"topic": topic, "year": year, "min_duration": dmin, "max_duration": dmax}.items() if v not in (None, "")},
                                "total": resp["total"], "status": status, "source": resp["source"], "took_ms": resp["took_ms"], "ts": round(time.time(), 3), "origin": origin})
        lg = "app.search" if origin == "user" else "app.shadow"
        self.log("INFO" if origin == "user" else "DEBUG", lg, f"search q={q!r} norm={norm!r} source={resp['source']} total={resp['total']} took={resp['took_ms']}ms key={key}")
        return resp

    def _search_compute(self, stems, topic, year, dmin, dmax, page, size, es_up) -> dict:
        scored = []
        for e in self.store.eps:
            if topic and topic not in e.get("topics", []):
                continue
            if year and int(year) != e.get("year"):
                continue
            if dmin and e["duration_sec"] < int(dmin):
                continue
            if dmax and e["duration_sec"] > int(dmax):
                continue
            t, d, tr = e["_lc"]
            sc = 0.0
            matched = 0
            for s in stems:
                c = t.count(s) * 3 + d.count(s) * 2 + (min(tr.count(s), 10) if es_up else 0)
                if c:
                    matched += 1
                    sc += 1 + math.log1p(c)
            if matched and (es_up or matched == len(stems)):
                scored.append((sc * (1 + matched) / (1 + len(stems)), e))
        scored.sort(key=lambda x: -x[0])
        facets = {"topics": {}, "years": {}}
        if es_up:
            for _, e in scored:
                for t in e.get("topics", []):
                    facets["topics"][t] = facets["topics"].get(t, 0) + 1
                facets["years"][str(e["year"])] = facets["years"].get(str(e["year"]), 0) + 1
        rx = re.compile(r"(?i)\b(" + "|".join(map(re.escape, stems)) + r")\w*") if stems else None

        def frags(text, n):
            out = []
            if not rx or not text:
                return out
            for m in rx.finditer(text):
                a, b = max(0, m.start() - 70), min(len(text), m.end() + 70)
                if out and a < out[-1][1]:
                    continue
                out.append((a, b))
                if len(out) >= n:
                    break
            return [rx.sub(lambda mm: f"<em>{mm.group(0)}</em>", text[a:b].replace("\n", " ")) for a, b in out]

        hits = []
        for sc, e in scored[(page - 1) * size: page * size]:
            hl = {}
            if es_up:
                if rx and rx.search(e["title"]):
                    hl["title"] = [rx.sub(lambda mm: f"<em>{mm.group(0)}</em>", e["title"])]
                hl["description"] = frags(e.get("description") or "", 1)
                hl["transcript"] = frags(e.get("transcript") or "", 2)
            hits.append({"episode_id": e["episode_id"], "show_title": e["show_title"], "title": e["title"], "topics": e.get("topics", []),
                         "published": e["published"], "duration_sec": e["duration_sec"], "score": round(sc * 4.2, 3) if es_up else 0.0,
                         "highlights": {k: v for k, v in hl.items() if v}})
        return {"hits": hits, "total": len(scored), "page": page, "page_size": size, "facets": facets}

    # ---------------------------------------------------------------- метрики
    def record(self, source: str, ms: float, ok: bool = True):
        self.samples.append((time.time(), source, ms, ok))
        if not ok:
            self.errors_read += 1


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    k = (len(vals) - 1) * p / 100
    f, c = math.floor(k), math.ceil(k)
    return round(vals[f] + (vals[c] - vals[f]) * (k - f), 2)


LAT = {"redis": (0.6, 0.35), "elastic": (24.0, 0.45), "mongo": (4.0, 0.4), "neo4j": (9.0, 0.5)}


def lat(source: str, load: float = 0.0) -> float:
    mu, sig = LAT[source]
    return round(RNG.lognormvariate(math.log(mu * (1 + load)), sig), 2)


def ticker(st: State):
    """Щосекундний «тік»: генератор, тіньовий читач, outbox, серія метрик, логи."""
    last_sig = None
    n = 0
    while True:
        time.sleep(1.0 - (time.time() % 1.0) + 0.005)
        n += 1
        _TL.delay = 0.0
        with LOCK:
            now = time.time()
            topo = st.topology(now)
            # --- події кластера в лог
            sig = {rs["name"]: rs["primary"] for rs in topo["replica_sets"]}
            sig["_down"] = tuple(s["name"] for s in topo["servers"] if not s["up"])
            if last_sig and sig != last_sig:
                for k, v in sig.items():
                    if k == "_down":
                        for s in set(v) - set(last_sig["_down"]):
                            st.log("ERROR", "app.cluster", f"{s}: сервер недоступний (heartbeat timeout)")
                        for s in set(last_sig["_down"]) - set(v):
                            st.log("INFO", "app.cluster", f"{s}: сервер знову доступний")
                    elif last_sig.get(k) != v:
                        st.log("WARNING", "app.cluster", f"{k}: PRIMARY {last_sig.get(k) or 'немає'} → {v or 'немає (вибори)'}")
            last_sig = sig
            paused = None
            if "mongo" in st.forced_down:
                paused = "MongoDB недоступний (mongos не відповідає)"
            elif topo["_no_primary"]:
                paused = f"{', '.join(topo['_no_primary'])}: немає PRIMARY — очікуємо вибори"
            st.cur_paused = paused if st.gen_running else None
            es_up, neo_up = st.comp_up("elastic"), st.comp_up("neo4j")

            # --- генератор
            w = {"mongo": 0.0, "elastic": 0.0, "neo4j": 0.0}
            bms = {"mongo": None, "elastic": None, "neo4j": None}
            actual = 0.0
            if st.gen_running and not paused:
                actual = st.gen_speed * RNG.uniform(0.965, 1.0)
                st.total_loaded += int(actual)
                w["mongo"] = actual
                bms["mongo"] = round(18 + st.gen_speed * 0.012 + RNG.random() * 6, 1)
                if es_up:
                    drain = min(st.outbox["elastic"], 3000)
                    st.outbox["elastic"] -= drain
                    w["elastic"] = actual * RNG.uniform(0.97, 1.0) + drain
                    bms["elastic"] = round(35 + st.gen_speed * 0.02 + RNG.random() * 15, 1)
                else:
                    st.outbox["elastic"] += int(actual)
                neo_cap = 2600
                if neo_up:
                    v = min(actual, neo_cap) * RNG.uniform(0.95, 1.0)
                    st.outbox["neo4j"] += int(max(0, actual - v))
                    drain = min(st.outbox["neo4j"], max(0, neo_cap - v))
                    st.outbox["neo4j"] -= int(drain)
                    w["neo4j"] = v + drain
                    bms["neo4j"] = round(55 + min(actual, neo_cap) * 0.03 + RNG.random() * 20, 1)
                else:
                    st.outbox["neo4j"] += int(actual)
                if now - st.last_epoch_bump > 30:
                    st.epoch += 1
                    st.last_epoch_bump = now
                    st.log("DEBUG", "app.services.redis_service", f"cache epoch bump → v{st.epoch}")
                if n % 5 == 0:
                    st.log("INFO", "app.loader", f"записано {int(actual)} док/с · всього {st.total_loaded} · mongo {bms['mongo']} мс, es {bms['elastic']} мс, neo4j {bms['neo4j']} мс")
                st.log("DEBUG", "app.loader", f"batch 500 → mongo insert_many {bms['mongo']} мс | es bulk {bms['elastic']} мс | neo4j UNWIND MERGE {bms['neo4j']} мс")
                st.log("DEBUG", "app.services.mongodb_service", f"insert_many n=500 ordered=False took={bms['mongo']}ms")
            elif st.gen_running and paused and n % 3 == 0:
                st.log("WARNING", "app.loader", f"генератор на паузі: {paused}")
            elif not st.gen_running and es_up and st.outbox["elastic"]:
                drain = min(st.outbox["elastic"], 3000); st.outbox["elastic"] -= drain; w["elastic"] = drain
            if not neo_up and st.gen_running and not st.needs_resync["neo4j"] and n % 5 == 0:
                st.log("ERROR", "app.services.neo4j_service", "ServiceUnavailable: Couldn't connect to neo4j:7687 — запис у outbox")
            if not es_up and n % 5 == 0:
                st.log("ERROR", "app.services.elasticsearch_service", "ConnectionError: elasticsearch:9200 — пошук через MongoDB fallback")
            if "redis" in st.forced_down and n % 7 == 0:
                st.log("WARNING", "app.services.redis_service", "Redis недоступний — кешування вимкнено")
            for k in ("elastic", "neo4j"):
                if st.outbox[k] > st.max_outbox and not st.needs_resync[k]:
                    st.needs_resync[k] = True
                    st.log("ERROR", "app.loader", f"outbox {k} перевищив {st.max_outbox} — потрібен повний resync")
            # resync
            for k, r in st.resync.items():
                if r["running"]:
                    r["done"] = min(r["total"], r["done"] + 25000)
                    if r["done"] >= r["total"]:
                        r["running"] = False
                        st.outbox[k] = 0
                        st.needs_resync[k] = False
                        st.log("INFO", "app.loader", f"resync {k} завершено: {r['total']} документів")
            st.cur_write = {"actual": actual, "per_db": w, "batch_ms": bms}

            # --- тіньовий читач (синтетичні запити + кілька реальних пошуків)
            load = st.gen_speed / 5000 * 0.6 if st.gen_running else 0
            sh_n = 0
            reps = 0
            if st.shadow_rps > 0:
                sh_n = max(0, int(round(st.shadow_rps * RNG.uniform(0.95, 1.03))))
                real = min(2, sh_n)
                words = ["машинне навчання", "квантова механіка", "стартап інвестиції", "історія кіно", "нейромережі", "фізика", "режисер", "імперія", "трансформери", "раунд інвестицій", "архів", "експеримент"]
                for i in range(sh_n):
                    kind = RNG.choices(list(st.shadow_mix), weights=list(st.shadow_mix.values()))[0]
                    repeat = RNG.random() < st.shadow_repeat and st.shadow_pool
                    reps += 1 if repeat else 0
                    if i < real and kind == "search" and st.comp_up("elastic"):
                        q = RNG.choice(list(st.shadow_pool)) if repeat else RNG.choice(words) + ("" if RNG.random() < .5 else " " + RNG.choice(words).split()[0])
                        st.shadow_pool.append(q)
                        try:
                            st.do_search({"query": q, "topic": RNG.choice([None, None, None] + TOPICS)}, origin="shadow")
                        except HttpError:
                            st.record("elastic", 0, ok=False)
                        continue
                    if kind == "search":
                        if repeat and st.comp_up("redis"):
                            st.hits += 1; st.record("redis", lat("redis"))
                        elif st.comp_up("elastic"):
                            if st.comp_up("redis"):
                                st.misses += 1
                            st.record("elastic", lat("elastic", load))
                        else:
                            st.record("mongo", lat("mongo", load) * 8)
                    elif kind in ("episode", "list"):
                        st.record("mongo", lat("mongo", load), ok=st.comp_up("mongo"))
                    else:
                        st.record("neo4j", lat("neo4j", load), ok=neo_up)
                st.shadow_actual = sh_n
                st.shadow_actual_rep = reps / sh_n if sh_n else 0
                if n % 10 == 0:
                    st.log("INFO", "app.shadow", f"тіньовий читач: {sh_n} запитів/с, повтори {st.shadow_actual_rep:.0%}")
            else:
                st.shadow_actual = 0.0
                st.shadow_actual_rep = 0.0

            # --- агрегація вікна читання (5 с для згладжування)
            while st.samples and st.samples[0][0] < now - 5:
                st.samples.popleft()
            last1 = [s for s in st.samples if s[0] >= now - 1]
            all5 = [s[2] for s in st.samples if s[3]]
            by = {}
            for src in ("redis", "elastic", "mongo", "neo4j"):
                v = [s[2] for s in st.samples if s[1] == src and s[3]]
                if v:
                    by[src] = {"count": len(v), "p50_ms": pct(v, 50), "p95_ms": pct(v, 95)}
            total_q = st.hits + st.misses
            rps5 = round(len(st.samples) / 5.0, 1)
            st.cur_read = {"rps": rps5, "p50_ms": pct(all5, 50), "p95_ms": pct(all5, 95), "p99_ms": pct(all5, 99),
                           "errors": st.errors_read, "by_source": by}
            hit_rate_win = None
            win_hits = sum(1 for s in st.samples if s[1] == "redis")
            win_search = sum(1 for s in st.samples if s[1] in ("redis", "elastic"))
            if win_search:
                hit_rate_win = round(win_hits / win_search, 3)
            st.series.append({
                "ts": int(now), "write_rps": round(actual, 1), "mongo_rps": round(w["mongo"], 1), "elastic_rps": round(w["elastic"], 1), "neo4j_rps": round(w["neo4j"], 1),
                "read_rps": rps5, "p50_ms": st.cur_read["p50_ms"], "p95_ms": st.cur_read["p95_ms"],
                "cache_hit_rate": hit_rate_win if hit_rate_win is not None else (round(st.hits / total_q, 3) if total_q else None),
                "redis_p50_ms": by.get("redis", {}).get("p50_ms"), "elastic_p50_ms": by.get("elastic", {}).get("p50_ms"),
                "mongo_p50_ms": by.get("mongo", {}).get("p50_ms"), "neo4j_p50_ms": by.get("neo4j", {}).get("p50_ms"),
                "errors": sum(1 for s in last1 if not s[3]),
            })


# =============================================================================
# HTTP-обробники
# =============================================================================
ROUTES: list[tuple[str, re.Pattern, callable]] = []


def route(method: str, pattern: str):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


def q1(qs: dict, k: str, default=None):
    v = qs.get(k)
    return v[0] if v else default


def qi(qs, k, default=None):
    v = q1(qs, k)
    try:
        return int(v) if v not in (None, "") else default
    except ValueError:
        raise HttpError(422, f"{k} має бути цілим числом")


ST: State = None  # type: ignore


@route("GET", "/api/health")
def h_health(qs, body):
    return {"status": "ok", "stubs": True}


@route("GET", "/api/health/deep")
def h_health_deep(qs, body):
    comps = {}
    for c, detail in (("mongo", "mongos-1,mongos-2"), ("elastic", "green"), ("neo4j", ""), ("redis", "")):
        up = ST.comp_up(c)
        base = {"mongo": 1.1, "elastic": 2.8, "neo4j": 1.9, "redis": 0.35}[c]
        comps[c] = {"up": up, "ping_ms": round(base * RNG.uniform(0.7, 1.5), 2) if up else None, "detail": detail if up else "connection refused"}
    downs = [c for c, v in comps.items() if not v["up"]]
    overall = "ok" if not downs else ("down" if "mongo" in downs else "degraded")
    return {"overall": overall, "components": comps}


# ---------------------------------------------------------------- епізоди
def list_item(e):
    return {k: e.get(k) for k in ("episode_id", "show_id", "show_title", "title", "topics", "guest_names", "published", "duration_sec")}


def public(e):
    return {k: v for k, v in e.items() if not k.startswith("_")}


@route("GET", "/api/episodes")
def h_episodes(qs, body):
    ST.require("mongo")
    topic, year = q1(qs, "topic"), qi(qs, "year")
    dmin, dmax = qi(qs, "min_duration"), qi(qs, "max_duration")
    page, size = max(1, qi(qs, "page", 1)), max(1, min(100, qi(qs, "page_size", 20)))
    items = [e for e in ST.store.eps if (not topic or topic in e.get("topics", [])) and (not year or e["year"] == year)
             and (dmin is None or e["duration_sec"] >= dmin) and (dmax is None or e["duration_sec"] <= dmax)]
    delay(lat("mongo") / 1000)
    ST.record("mongo", lat("mongo"))
    return {"items": [list_item(e) for e in items[(page - 1) * size: page * size]], "total": len(items), "page": page,
            "page_size": size, "pages": max(1, math.ceil(len(items) / size))}


@route("POST", "/api/episodes")
def h_episode_create(qs, body):
    ST.require("mongo")
    if not body or "episode_id" not in body:
        raise HttpError(422, "episode_id обов'язковий")
    e = dict(body)
    e["_lc"] = (e.get("title", "").lower(), e.get("description", "").lower(), (e.get("transcript") or "").lower())
    ST.store.eps.insert(0, e)
    ST.store.by_id[e["episode_id"]] = e
    ST.epoch += 1
    return public(e)


@route("GET", r"/api/episodes/(?P<id>[^/]+)")
def h_episode(qs, body, id):
    ST.require("mongo")
    e = ST.store.by_id.get(id)
    if not e:
        raise HttpError(404, f"Епізод {id} не знайдено")
    ST.record("mongo", lat("mongo"))
    return public(e)


@route("PUT", r"/api/episodes/(?P<id>[^/]+)")
def h_episode_put(qs, body, id):
    ST.require("mongo")
    e = ST.store.by_id.get(id)
    if not e:
        raise HttpError(404, f"Епізод {id} не знайдено")
    e.update({k: v for k, v in (body or {}).items() if k != "episode_id"})
    ST.epoch += 1
    return public(e)


@route("DELETE", r"/api/episodes/(?P<id>[^/]+)")
def h_episode_del(qs, body, id):
    ST.require("mongo")
    e = ST.store.by_id.pop(id, None)
    if not e:
        raise HttpError(404, f"Епізод {id} не знайдено")
    ST.store.eps.remove(e)
    ST.epoch += 1
    return {"deleted": id}


@route("GET", r"/api/shows/(?P<id>[^/]+)")
def h_show(qs, body, id):
    ST.require("mongo")
    s = ST.store.shows.get(id)
    if not s:
        raise HttpError(404, f"Подкаст {id} не знайдено")
    eps = [ST.store.by_id[x] for x in s["episodes"] if x in ST.store.by_id]
    eps.sort(key=lambda e: e["published"], reverse=True)
    return {"show_id": s["show_id"], "show_title": s["show_title"], "topics": s["topics"], "host_ids": s["host_ids"], "host_names": s["host_names"],
            "episode_count": len(eps), "recent_episodes": [{k: e[k] for k in ("episode_id", "title", "published", "duration_sec")} for e in eps[:15]]}


@route("GET", "/api/aggregations/topics")
def h_agg_topics(qs, body):
    ST.require("mongo")
    out = {}
    for e in ST.store.eps:
        for t in e.get("topics", []):
            out[t] = out.get(t, 0) + 1
    return out


@route("GET", "/api/aggregations/duration")
def h_agg_duration(qs, body):
    ST.require("mongo")
    acc = {}
    for e in ST.store.eps:
        for t in e.get("topics", []):
            a = acc.setdefault(t, [0, 0]); a[0] += e["duration_sec"]; a[1] += 1
    return {t: a[0] / a[1] for t, a in acc.items()}


# ---------------------------------------------------------------- пошук
@route("POST", "/api/search")
def h_search(qs, body):
    if not isinstance(body, dict) or not str(body.get("query", "")).strip():
        raise HttpError(422, "query обов'язковий")
    return ST.do_search(body)


@route("GET", "/api/search/suggest")
def h_suggest(qs, body):
    ST.require("elastic")
    q = (q1(qs, "q") or "").strip().lower()
    if len(q) < 1:
        return []
    seen, out = set(), []
    for e in ST.store.eps:
        t = e["title"]
        if q in t.lower() and t not in seen:
            seen.add(t)
            out.append({"text": t, "score": round(10 - len(out) * 0.7 + RNG.random(), 2)})
            if len(out) >= 8:
                break
    return out


@route("GET", "/api/search/recent")
def h_recent(qs, body):
    ST.require("redis")
    origin, limit = q1(qs, "origin", "user"), qi(qs, "limit", 50)
    return [r for r in ST.recent if origin == "all" or r["origin"] == origin][:limit]


# ---------------------------------------------------------------- люди / граф
def person_detail(pid):
    st = ST.store
    if pid not in st.persons:
        return None
    apps = []
    for eid in st.guest_eps.get(pid, []):
        e = st.by_id.get(eid)
        if e:
            apps.append({"episode_id": eid, "title": e["title"], "show_title": e["show_title"], "published": e["published"]})
    apps.sort(key=lambda a: a["published"], reverse=True)
    hosted = [{"show_id": s, "show_title": st.shows[s]["show_title"]} for s in sorted(st.host_shows.get(pid, []))]
    return {"person_id": pid, "name": st.persons[pid], "hosted_shows": hosted, "guest_appearances": apps, "total_appearances": len(apps)}


@route("GET", r"/api/people/(?P<id>[^/]+)")
def h_person(qs, body, id):
    ST.require("neo4j")
    ST.record("neo4j", lat("neo4j"))
    d = person_detail(id)
    if not d:
        raise HttpError(404, f"Людину {id} не знайдено")
    return d


@route("GET", r"/api/recommendations/by-topic/(?P<id>[^/]+)")
def h_rec_topic(qs, body, id):
    ST.require("neo4j")
    s1 = ST.store.shows.get(id)
    if not s1:
        return []
    out = []
    for s in ST.store.shows.values():
        if s["show_id"] == id:
            continue
        common = [t for t in s["topics"] if t in s1["topics"]]
        if common:
            out.append({"show_id": s["show_id"], "show_title": s["show_title"], "topics": s["topics"], "common": common, "score": len(common)})
    out.sort(key=lambda x: (-x["score"], x["show_id"]))
    return out[: qi(qs, "limit", 5)]


@route("GET", r"/api/recommendations/by-guest/(?P<id>[^/]+)")
def h_rec_guest(qs, body, id):
    ST.require("neo4j")
    st = ST.store
    acc = {}
    for g in st.ep_guests.get(id, []):
        for eid in st.guest_eps.get(g, []):
            if eid != id:
                acc.setdefault(eid, []).append(st.persons.get(g, g))
    out = []
    for eid, names in acc.items():
        e = st.by_id[eid]
        out.append({"episode_id": eid, "title": e["title"], "show_title": e["show_title"], "published": e["published"],
                    "guest_name": names[0], "shared_guests": names, "score": len(names)})
    out.sort(key=lambda x: (-x["score"], x["published"]), reverse=False)
    out.sort(key=lambda x: -x["score"])
    return out[: qi(qs, "limit", 5)]


@route("GET", "/api/graph/search-persons")
def h_search_persons(qs, body):
    ST.require("neo4j")
    name = (q1(qs, "name") or "").lower()
    if not name:
        raise HttpError(422, "name обов'язковий")
    st = ST.store
    out = []
    for pid, nm in st.persons.items():
        if name in nm.lower():
            eps = st.guest_eps.get(pid, [])
            out.append({"person_id": pid, "name": nm, "episodes": len(eps), "shows": len({st.by_id[e]["show_id"] for e in eps})})
    out.sort(key=lambda x: -x["episodes"])
    return out[: qi(qs, "limit", 20)]


@route("GET", "/api/graph/top-guests")
def h_top_guests(qs, body):
    ST.require("neo4j")
    st = ST.store
    out = []
    for pid, eps in st.guest_eps.items():
        shows = []
        for e in eps:
            t = st.by_id[e]["show_title"]
            if t not in shows:
                shows.append(t)
        if len(shows) > 1:
            out.append({"person_id": pid, "name": st.persons[pid], "shows_count": len(shows), "episodes_count": len(eps), "show_names": shows[:5]})
    out.sort(key=lambda x: (-x["shows_count"], -x["episodes_count"]))
    return out[: qi(qs, "limit", 20)]


@route("GET", "/api/graph/shows")
def h_graph_shows(qs, body):
    ST.require("neo4j")
    topic = q1(qs, "topic")
    st = ST.store
    out = []
    for s in st.shows.values():
        if topic and topic not in s["topics"]:
            continue
        guests = {g for e in s["episodes"] for g in st.ep_guests.get(e, [])}
        out.append({"show_id": s["show_id"], "show_title": s["show_title"], "topics": s["topics"], "episode_count": len(s["episodes"]), "guest_count": len(guests)})
    out.sort(key=lambda x: -x["episode_count"])
    return out[: qi(qs, "limit", 50)]


@route("GET", "/api/graph/common-guests")
def h_common(qs, body):
    ST.require("neo4j")
    s1, s2 = q1(qs, "show1"), q1(qs, "show2")
    st = ST.store
    if s1 == s2 or s1 not in st.shows or s2 not in st.shows:
        return []
    out = []
    for pid, eps in st.guest_eps.items():
        e1 = [st.by_id[e]["title"] for e in eps if st.by_id[e]["show_id"] == s1]
        e2 = [st.by_id[e]["title"] for e in eps if st.by_id[e]["show_id"] == s2]
        if e1 and e2:
            out.append({"person_id": pid, "name": st.persons[pid], "show1_episodes": e1[:5], "show2_episodes": e2[:5], "total_appearances": len(e1) + len(e2)})
    out.sort(key=lambda x: -x["total_appearances"])
    return out


@route("GET", "/api/graph/shortest-path")
def h_path(qs, body):
    ST.require("neo4j")
    a, b = q1(qs, "person1"), q1(qs, "person2")
    st = ST.store
    if a not in st.persons or b not in st.persons:
        return {"path_nodes": [], "path_length": -1}

    def nbrs(node):
        t, i = node
        if t == "person":
            return [("episode", e) for e in st.guest_eps.get(i, [])]
        if t == "episode":
            return [("person", g) for g in st.ep_guests.get(i, [])] + [("show", st.by_id[i]["show_id"])]
        return [("episode", e) for e in st.shows[i]["episodes"]]

    start, goal = ("person", a), ("person", b)
    prev = {start: None}
    dq = deque([start])
    while dq:
        cur = dq.popleft()
        if cur == goal:
            break
        for nb in nbrs(cur):
            if nb not in prev:
                prev[nb] = cur
                dq.append(nb)
    if goal not in prev:
        return {"path_nodes": [], "path_length": -1}
    path, cur = [], goal
    while cur:
        path.append(cur)
        cur = prev[cur]
    path.reverse()

    def lab(n):
        t, i = n
        return st.persons[i] if t == "person" else st.by_id[i]["title"] if t == "episode" else st.shows[i]["show_title"]
    return {"path_nodes": [{"type": t, "id": i, "label": lab((t, i))} for t, i in path], "path_length": len(path) - 1}


@route("GET", r"/api/graph/collaborations/(?P<id>[^/]+)")
def h_collab(qs, body, id):
    ST.require("neo4j")
    depth = max(1, min(3, qi(qs, "depth", 2)))
    st = ST.store
    co = lambda p: {g for e in st.guest_eps.get(p, []) for g in st.ep_guests.get(e, []) if g != p}
    visited, frontier, nodes = {id}, [id], []
    for lvl in range(1, depth + 1):
        found = sorted({g for p in frontier for g in co(p)} - visited)[: max(0, 60 - len(nodes))]
        nodes += [{"person_id": g, "name": st.persons.get(g, g), "distance": lvl} for g in found]
        visited |= set(found)
        frontier = found
    ids = list(visited)
    edges = []
    for i, p in enumerate(ids):
        ep_p = set(st.guest_eps.get(p, []))
        for q in ids[i + 1:]:
            w = len(ep_p & set(st.guest_eps.get(q, [])))
            if w:
                a, b = sorted((p, q))
                edges.append({"from": a, "to": b, "weight": w})
    return {"center": id, "depth": depth, "nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- статистика / генератор
@route("GET", "/api/stats")
def h_stats(qs, body):
    st = ST
    mongo = len(st.store.eps) + st.total_loaded
    tq = st.hits + st.misses
    return {"total_records": mongo, "mongo_count": mongo if st.comp_up("mongo") else 0,
            "elastic_count": max(0, mongo - st.outbox["elastic"]) if st.comp_up("elastic") else 0,
            "neo4j_nodes": {"persons": len(st.store.persons) + st.total_loaded // 40, "episodes": max(0, mongo - st.outbox["neo4j"]), "shows": len(st.store.shows)} if st.comp_up("neo4j") else {},
            "cache": {"total_queries": tq, "cache_hits": st.hits, "cache_misses": st.misses, "hit_rate": round(st.hits / tq, 4) if tq else 0.0},
            "generator": {"running": st.gen_running, "speed": st.gen_speed, "total_loaded": st.total_loaded}}


def gen_status():
    st = ST
    return {"running": st.gen_running, "speed": st.gen_speed, "total_loaded": st.total_loaded, "error": st.gen_error,
            "offset": st.total_loaded % st.corpus_size, "cycle": st.total_loaded // st.corpus_size, "paused_reason": getattr(st, "cur_paused", None)}


@route("GET", "/api/generator/status")
def h_gen_status(qs, body):
    return gen_status()


@route("GET", "/api/generator/speed")
def h_gen_speed_get(qs, body):
    return {"speed": ST.gen_speed}


@route("POST", "/api/generator/speed")
def h_gen_speed(qs, body):
    v = int((body or {}).get("speed", 100))
    ST.gen_speed = max(10, min(5000, v))
    ST.log("INFO", "app.loader", f"швидкість генератора → {ST.gen_speed} зап/с")
    return {"speed": ST.gen_speed}


@route("POST", "/api/generator/start")
def h_gen_start(qs, body):
    ST.gen_running = True
    ST.log("INFO", "app.loader", f"генератор запущено ({ST.gen_speed} зап/с)")
    return gen_status()


@route("POST", "/api/generator/stop")
def h_gen_stop(qs, body):
    ST.gen_running = False
    ST.log("INFO", "app.loader", "генератор зупинено")
    return gen_status()


@route("POST", "/api/generator/reset")
def h_gen_reset(qs, body):
    delay(0.6)
    ST.gen_running = False
    ST.total_loaded = 0
    ST.cache.clear()
    ST.epoch += 1
    ST.outbox = {"elastic": 0, "neo4j": 0}
    ST.needs_resync = {"elastic": False, "neo4j": False}
    ST.log("WARNING", "app.loader", "RESET: очищено MongoDB, Elasticsearch, Neo4j, кеш Redis")
    return {"status": "ok"}


# ---------------------------------------------------------------- метрики / тіньовий читач
@route("GET", "/api/metrics/live")
def h_metrics(qs, body):
    st = ST
    cw = getattr(st, "cur_write", {"actual": 0, "per_db": {"mongo": 0, "elastic": 0, "neo4j": 0}, "batch_ms": {}})
    per_db = {k: {"rps": round(cw["per_db"][k], 1), "batch_ms": cw["batch_ms"].get(k), "errors": st.per_db_errors[k]} for k in ("mongo", "elastic", "neo4j")}
    tq = st.hits + st.misses
    cpu = 4 + (st.gen_speed / 70 if st.gen_running else 0) + st.shadow_rps * 0.12 + RNG.random() * 3
    return {
        "ts": round(time.time(), 3),
        "write": {"running": st.gen_running, "target_rps": st.gen_speed, "actual_rps": round(cw["actual"], 1), "total_written": st.total_loaded,
                  "per_db": per_db, "paused_reason": getattr(st, "cur_paused", None),
                  "outbox": {"elastic": st.outbox["elastic"], "neo4j": st.outbox["neo4j"], "needs_resync": dict(st.needs_resync)}},
        "read": getattr(st, "cur_read", {"rps": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None, "errors": 0, "by_source": {}}),
        "shadow": {"running": st.shadow_rps > 0, "target_rps": st.shadow_rps, "actual_rps": st.shadow_actual, "repeat_ratio": st.shadow_repeat,
                   "actual_repeat_ratio": round(st.shadow_actual_rep, 3)},
        "cache": {"hits": st.hits, "misses": st.misses, "hit_rate": round(st.hits / tq, 4) if tq else 0.0,
                  "keys": sum(1 for k in st.cache if k.startswith(f"search:v{st.epoch}:")), "epoch": st.epoch},
        "process": {"cpu_percent": round(min(97, cpu), 1), "rss_mb": round(150 + st.total_loaded / 25000 + len(st.cache) * 0.02, 1)},
        "series": list(st.series),
    }


def shadow_obj():
    return {"running": ST.shadow_rps > 0, "rps": ST.shadow_rps, "repeat_ratio": ST.shadow_repeat, "mix": ST.shadow_mix}


@route("GET", "/api/shadow")
def h_shadow(qs, body):
    return shadow_obj()


@route("POST", "/api/shadow")
def h_shadow_set(qs, body):
    b = body or {}
    if "rps" in b:
        ST.shadow_rps = max(0, min(200, int(b["rps"])))
    if "repeat_ratio" in b:
        ST.shadow_repeat = max(0.0, min(0.2, float(b["repeat_ratio"])))
    ST.log("INFO", "app.shadow", f"тіньовий читач: rps={ST.shadow_rps}, repeat_ratio={ST.shadow_repeat}")
    return shadow_obj()


# ---------------------------------------------------------------- кластер
@route("GET", "/api/cluster/topology")
def h_topology(qs, body):
    t = ST.topology()
    t.pop("_no_primary", None)
    return t


# ---------------------------------------------------------------- аналітика
def shard_name(i):
    return f"shard{i + 1}RS"


@route("GET", "/api/analytics/mapreduce")
def h_mapreduce(qs, body):
    ST.require("mongo")
    metric = q1(qs, "metric", "topics")
    if metric not in ("topics", "duration", "guests", "years"):
        raise HttpError(422, "metric: topics|duration|guests|years")
    st = ST.store
    topo = ST.topology()
    parts = [[], [], []]
    for e in st.eps:
        parts[st.shard_of[e["show_id"]]].append(e)

    def partial(eps):
        out = {}
        for e in eps:
            if metric == "topics":
                for t in e.get("topics", []):
                    out[t] = out.get(t, 0) + 1
            elif metric == "years":
                out[str(e["year"])] = out.get(str(e["year"]), 0) + 1
            elif metric == "guests":
                for g in e.get("guest_names") or []:
                    out[g] = out.get(g, 0) + 1
            else:
                for t in e.get("topics", []):
                    a = out.setdefault(t, {"sum": 0, "count": 0})
                    a["sum"] += e["duration_sec"]; a["count"] += 1
        if metric == "duration":
            for a in out.values():
                a["avg"] = round(a["sum"] / a["count"], 1)
        return out

    maps, full = [], []
    for i, eps in enumerate(parts):
        rs = topo["replica_sets"][i]
        members = [m for s in topo["servers"] for m in s["members"] if m["rs"] == rs["name"]]
        sec = [m for m in members if m["state"] == "SECONDARY"]
        src = sec[0] if sec else next((m for m in members if m["state"] == "PRIMARY"), None)
        if not src:
            raise HttpError(503, f"{rs['name']}: немає доступних членів", "mongo")
        p = partial(eps)
        full.append(p)
        took = round(12 + len(eps) * 0.03 + RNG.random() * 15, 1)
        shown = dict(sorted(p.items(), key=lambda kv: -kv[1])[:20]) if metric == "guests" else p
        maps.append({"shard": rs["name"], "host": src["host"], "read_from": src["state"], "docs_scanned": len(eps), "took_ms": took, "partial": shown})
    t0 = time.perf_counter()
    res = {}
    for p in full:
        for k, v in p.items():
            if metric == "duration":
                a = res.setdefault(k, {"sum": 0, "count": 0}); a["sum"] += v["sum"]; a["count"] += v["count"]
            else:
                res[k] = res.get(k, 0) + v
    if metric == "duration":
        for a in res.values():
            a["avg"] = round(a["sum"] / a["count"], 1)
    if metric == "guests":
        res = dict(sorted(res.items(), key=lambda kv: -kv[1])[:20])
    red_ms = round((time.perf_counter() - t0) * 1000 + 0.2, 2)
    mx = max(m["took_ms"] for m in maps)
    delay(mx / 1000)
    return {"metric": metric, "map": maps, "reduce": {"took_ms": red_ms, "result": res}, "total_ms": round(mx + red_ms + 2.5, 1),
            "check": {"mongos_aggregate_ms": round(mx * 1.35 + 8, 1), "equal": True}}


@route("GET", "/api/analytics/explain")
def h_explain(qs, body):
    ST.require("mongo")
    kind = q1(qs, "kind", "targeted")
    st = ST.store
    if kind == "targeted":
        sid = q1(qs, "show_id", "show_0001")
        n = len(st.shows.get(sid, {}).get("episodes", []))
        sh = shard_name(st.shard_of.get(sid, int(hashlib.md5(sid.encode()).hexdigest(), 16) % 3))
        took = round(1.5 + RNG.random() * 2, 1)
        raw = {"queryPlanner": {"mongosPlannerVersion": 1, "winningPlan": {"stage": "SINGLE_SHARD", "shards": [
            {"shardName": sh, "winningPlan": {"stage": "FETCH", "inputStage": {"stage": "IXSCAN", "indexName": "show_id_hashed", "keyPattern": {"show_id": "hashed"}}}}]}},
            "executionStats": {"nReturned": n, "executionTimeMillis": int(took), "totalKeysExamined": n, "totalDocsExamined": n}}
        return {"kind": "targeted", "query": {"show_id": sid}, "stage": "SINGLE_SHARD", "shards": [sh], "n_returned": n, "docs_examined": n,
                "keys_examined": n, "took_ms": took, "index": "show_id_hashed", "raw": raw}
    year = qi(qs, "year", 2024)
    per = [sum(1 for e in st.eps if e["year"] == year and st.shard_of[e["show_id"]] == i) for i in range(3)]
    n = sum(per)
    took = round(7 + RNG.random() * 6, 1)
    raw = {"queryPlanner": {"winningPlan": {"stage": "SHARD_MERGE", "shards": [
        {"shardName": shard_name(i), "winningPlan": {"stage": "FETCH", "inputStage": {"stage": "IXSCAN", "indexName": "year_1"}}} for i in range(3)]}},
        "executionStats": {"nReturned": n, "executionTimeMillis": int(took), "totalKeysExamined": n, "totalDocsExamined": n,
                           "executionStages": {"stage": "SHARD_MERGE", "shards": [{"shardName": shard_name(i), "nReturned": per[i]} for i in range(3)]}}}
    return {"kind": "scatter", "query": {"year": year}, "stage": "SHARD_MERGE", "shards": [shard_name(i) for i in range(3)], "n_returned": n,
            "docs_examined": n, "keys_examined": n, "took_ms": took, "index": "year_1", "raw": raw}


@route("POST", "/api/analytics/shard-write-bench")
def h_bench(qs, body):
    ST.require("mongo")
    n = max(100, min(100000, int((body or {}).get("n", 5000))))
    s_rate, m_rate = RNG.uniform(2200, 2600), RNG.uniform(3700, 4300)
    s_ms, m_ms = n / s_rate * 1000, n / m_rate * 1000
    delay(min(3.0, (s_ms + m_ms) / 1000 / 4))
    dist = [0, 0, 0]
    for i in range(n):
        dist[int(hashlib.md5(f"bench_{i}".encode()).hexdigest(), 16) % 3] += 1
    ST.log("INFO", "app.services.mongodb_service", f"shard-write-bench n={n}: single {s_ms:.0f} мс, sharded {m_ms:.0f} мс")
    return {"n": n, "single": {"collection": "bench_single", "shards": 1, "took_ms": round(s_ms, 1), "docs_per_sec": round(s_rate, 1)},
            "sharded": {"collection": "bench_sharded", "shards": 3, "took_ms": round(m_ms, 1), "docs_per_sec": round(m_rate, 1)},
            "speedup": round(m_rate / s_rate, 2), "distribution": {shard_name(i): dist[i] for i in range(3)}}


# ---------------------------------------------------------------- логи
@route("GET", "/api/logs")
def h_logs(qs, body):
    q = (q1(qs, "q") or "").lower()
    lv = State.LV.get((q1(qs, "level") or "DEBUG").upper(), 10)
    lg = q1(qs, "logger") or ""
    limit = qi(qs, "limit", 200)
    out = [e for _, e in ST.logs if State.LV[e["level"]] >= lv and (not q or q in e["message"].lower() or q in e["logger"].lower()) and e["logger"].startswith(lg)]
    return out[-limit:]


@route("GET", "/api/logs/level")
def h_levels(qs, body):
    return ST.levels


@route("PUT", "/api/logs/level")
def h_levels_put(qs, body):
    b = body or {}
    level = str(b.get("level", "INFO")).upper()
    if level not in State.LV:
        raise HttpError(422, "level: DEBUG|INFO|WARNING|ERROR|CRITICAL")
    lg = b.get("logger")
    if lg:
        ST.levels["loggers"][lg] = level
    else:
        ST.levels["root"] = level
    ST.log("WARNING", "app.main", f"рівень логування {lg or 'root'} → {level}")
    return ST.levels


# ---------------------------------------------------------------- адміністрування
@route("GET", "/api/admin/outbox")
def h_outbox(qs, body):
    return {"elastic": {"size": ST.outbox["elastic"], "needs_resync": ST.needs_resync["elastic"]},
            "neo4j": {"size": ST.outbox["neo4j"], "needs_resync": ST.needs_resync["neo4j"]},
            "reconciler_running": True, "max_size": ST.max_outbox}


@route("POST", r"/api/admin/resync/(?P<target>elastic|neo4j)")
def h_resync(qs, body, target):
    ST.require(target)
    ST.require("mongo")
    r = ST.resync[target]
    if not r["running"]:
        r.update(running=True, done=0, total=len(ST.store.eps) + ST.total_loaded, error=None)
        ST.log("WARNING", "app.loader", f"resync {target} запущено: {r['total']} документів з MongoDB")
    return {"status": "started"}


@route("GET", "/api/admin/resync")
def h_resync_status(qs, body):
    return ST.resync


# ---------------------------------------------------------------- керування mock
@route("GET", "/api/_mock/toggle")
def h_mock_toggle(qs, body):
    c = q1(qs, "c")
    if c not in ("redis", "elastic", "neo4j", "mongo"):
        raise HttpError(422, "c: redis|elastic|neo4j|mongo")
    ST.forced_down ^= {c}
    ST.log("ERROR" if c in ST.forced_down else "INFO", "app.main", f"[mock] {c} {'вимкнено' if c in ST.forced_down else 'увімкнено'}")
    return h_mock_state(qs, body)


@route("GET", "/api/_mock/node")
def h_mock_node(qs, body):
    n = q1(qs, "n")
    if n not in {f"mongo-node-{x}" for x in "abcd"}:
        raise HttpError(422, "n: mongo-node-a..d")
    ST.forced_nodes ^= {n}
    return h_mock_state(qs, body)


@route("GET", "/api/_mock/state")
def h_mock_state(qs, body):
    return {"components_down": sorted(ST.forced_down), "nodes_down": sorted(ST.forced_nodes), "auto_failover": ST.failover}


# =============================================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "BDISMock/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # тиша в консолі
        pass

    def _send(self, status, payload, ctype="application/json; charset=utf-8", extra=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        u = urlparse(self.path)
        path = unquote(u.path)
        if path.startswith("/api/"):
            if path == "/api/logs/stream" and method == "GET":
                return self._sse(parse_qs(u.query))
            return self._api(method, path, parse_qs(u.query))
        return self._static(path)

    def _api(self, method, path, qs):
        t0 = time.perf_counter()
        body = None
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            try:
                body = json.loads(self.rfile.read(n) or b"null")
            except ValueError:
                return self._send(422, {"detail": "невалідний JSON"})
        for m, rx, fn in ROUTES:
            if m != method:
                continue
            mt = rx.match(path)
            if not mt:
                continue
            _TL.delay = 0.0
            try:
                with LOCK:
                    res = fn(qs, body, **mt.groupdict())
                status = 200
            except HttpError as e:
                status, res = e.status, {"detail": e.detail}
                if e.component:
                    res["component"] = e.component
            except Exception as e:  # noqa: BLE001
                status, res = 500, {"detail": f"mock error: {e!r}"}
            if getattr(_TL, "delay", 0.0):
                time.sleep(min(5.0, _TL.delay))
                _TL.delay = 0.0
            ms = (time.perf_counter() - t0) * 1000
            return self._send(status, res, extra={"X-Response-Time": f"{ms:.2f}"})
        self._send(404, {"detail": f"Not Found: {method} {path}"})

    def _sse(self, qs):
        lv = State.LV.get((q1(qs, "level") or "INFO").upper(), 20)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        with LOCK:
            last = ST.log_seq
        last_beat = time.time()
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while True:
                with ST.log_cond:
                    ST.log_cond.wait(timeout=1.0)
                    new = [(s, e) for s, e in ST.logs if s > last]
                if new:
                    last = new[-1][0]
                    chunk = "".join(f"event: log\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for _, e in new if State.LV[e["level"]] >= lv)
                    if chunk:
                        self.wfile.write(chunk.encode())
                        self.wfile.flush()
                if time.time() - last_beat > 15:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    last_beat = time.time()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        f = (FRONTEND / path.lstrip("/")).resolve()
        if FRONTEND not in f.parents or not f.is_file() or f.relative_to(FRONTEND).parts[0] == "dev":
            f = FRONTEND / "index.html"
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)


def main():
    global ST
    ap = argparse.ArgumentParser(description="BDIS UI mock backend")
    ap.add_argument("--port", type=int, default=8100)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA)
    ap.add_argument("--docs", type=int, default=1500, help="скільки епізодів читати з JSONL")
    ap.add_argument("--no-failover", action="store_true", help="вимкнути автоматичне падіння mongo-node-b")
    ap.add_argument("--warm", action="store_true", help="одразу запустити генератор (500/с) і тіньовий читач (20 RPS)")
    a = ap.parse_args()
    ST = State(Store(load_episodes(a.data, a.docs)), failover=not a.no_failover)
    if a.warm:
        ST.gen_running, ST.gen_speed, ST.shadow_rps = True, 500, 20
    threading.Thread(target=ticker, args=(ST,), daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"[mock] http://{a.host}:{a.port}/  (API: /api/…, failover {'вимк' if a.no_failover else 'увімк, цикл 70 с'})", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
