"""Сервіс кластера MongoDB: топологія, map-reduce по шардах, explain, бенчмарк запису.

Використовується роутерами /api/cluster/* та /api/analytics/* (docs/API.md §2.4, §2.5).

Принципи:
  * Топологія НІКОЛИ не кидає винятків: кожен член replica set опитується прямим
    підключенням (directConnection=True, короткий таймаут) паралельно через
    asyncio.gather; недоступний член => state DOWN. Ендпоінт має працювати, коли
    половина кластера лежить — саме це ми демонструємо.
  * Map-reduce: "map" виконується на КОЖНІЙ шарді окремо (пряме підключення до
    replica set шарди з read preference для аналітики => читаємо з SECONDARY),
    паралельно; "reduce" — злиття часткових результатів у Python.
  * USE_STUBS=true => статичні приклади правильної форми з "stub": true.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ASCENDING
from pymongo.errors import OperationFailure
from pymongo.monitoring import CommandListener

from app.config import settings
from app.services.mongodb_service import read_preference, write_concern_w

log = logging.getLogger(__name__)

CONFIG_RS = "configRS"
EPISODES = "episodes"
BENCH_SINGLE = "bench_single"
BENCH_SHARDED = "bench_sharded"
SHARD_KEY = {"show_id": "hashed"}

DIRECT_TIMEOUT_MS = 800
TOPOLOGY_CACHE_SEC = 1.0
PRIORITY_CACHE_SEC = 30.0
UP_STATES = {"PRIMARY", "SECONDARY", "ARBITER", "RECOVERING", "STARTUP2", "ROLLBACK"}

_SERVER_TYPE_TO_STATE = {
    "RSPrimary": "PRIMARY",
    "RSSecondary": "SECONDARY",
    "RSArbiter": "ARBITER",
    "Standalone": "STANDALONE",
    "Mongos": "MONGOS",
}


# ---------------------------------------------------------------------------
# Розбір налаштувань
# ---------------------------------------------------------------------------


def parse_replica_sets(value: str) -> dict[str, list[str]]:
    """"shard1RS=h:p,h:p;configRS=h:p" -> {"shard1RS": ["h:p", "h:p"], ...} (порядок збережено)."""
    result: dict[str, list[str]] = {}
    for part in value.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, hosts = part.split("=", 1)
        result[name.strip()] = [h.strip() for h in hosts.split(",") if h.strip()]
    return result


def parse_hosts(value: str) -> list[str]:
    return [h.strip() for h in value.split(",") if h.strip()]


def _server_name(host: str) -> str:
    return host.rsplit(":", 1)[0]


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 2)


# ---------------------------------------------------------------------------
# Слухач команд: який саме член replica set обслужив "map"
# ---------------------------------------------------------------------------


class _CommentAddressListener(CommandListener):
    """Запам'ятовує адресу сервера, на який пішла команда з певним comment."""

    def __init__(self) -> None:
        self.addresses: dict[str, tuple[str, int]] = {}

    def started(self, event) -> None:  # noqa: D401
        comment = event.command.get("comment") if hasattr(event.command, "get") else None
        if isinstance(comment, str) and comment.startswith("mr-"):
            self.addresses[comment] = event.connection_id

    def succeeded(self, event) -> None:
        pass

    def failed(self, event) -> None:
        pass


# ---------------------------------------------------------------------------
# Map-reduce: визначення метрик
# ---------------------------------------------------------------------------

_MAP_PIPELINES: dict[str, list[dict[str, Any]]] = {
    "topics": [
        {"$unwind": "$topics"},
        {"$group": {"_id": "$topics", "count": {"$sum": 1}}},
    ],
    "years": [
        {"$group": {"_id": "$year", "count": {"$sum": 1}}},
    ],
    "guests": [
        {"$unwind": "$guest_names"},
        {"$group": {"_id": "$guest_names", "count": {"$sum": 1}}},
    ],
    # avg не є асоціативним => map віддає (sum, count), reduce рахує avg
    "duration": [
        {"$unwind": "$topics"},
        {"$group": {"_id": "$topics", "sum": {"$sum": "$duration_sec"}, "count": {"$sum": 1}}},
    ],
}
METRICS = tuple(_MAP_PIPELINES)
GUESTS_TOP = 20


def _groups_to_partial(metric: str, groups: list[dict[str, Any]]) -> dict[str, Any]:
    partial: dict[str, Any] = {}
    for g in groups:
        key = "null" if g["_id"] is None else str(g["_id"])
        if metric == "duration":
            partial[key] = {"sum": g["sum"], "count": g["count"]}
        else:
            partial[key] = g["count"]
    return partial


def _reduce(metric: str, partials: list[dict[str, Any]]) -> dict[str, Any]:
    if metric == "duration":
        acc: dict[str, dict[str, float]] = {}
        for p in partials:
            for k, v in p.items():
                a = acc.setdefault(k, {"sum": 0, "count": 0})
                a["sum"] += v["sum"]
                a["count"] += v["count"]
        return {
            k: {"sum": v["sum"], "count": v["count"], "avg": round(v["sum"] / v["count"], 1) if v["count"] else 0.0}
            for k, v in sorted(acc.items())
        }
    total: dict[str, int] = {}
    for p in partials:
        for k, v in p.items():
            total[k] = total.get(k, 0) + v
    return dict(sorted(total.items(), key=lambda kv: (-kv[1], kv[0])))


def _present(metric: str, result: dict[str, Any]) -> dict[str, Any]:
    """Сортування/обрізка для відповіді. Для guests — топ-20 (сам reduce рахується по ПОВНИХ partial-ах)."""
    if metric == "guests":
        return dict(list(_reduce("guests", [result]).items())[:GUESTS_TOP])
    if metric == "duration":
        return _reduce("duration", [result])  # + avg, за ключем
    if metric == "years":
        return dict(sorted(result.items()))
    return _reduce(metric, [result])  # за спаданням кількості


# ---------------------------------------------------------------------------
# Explain helpers
# ---------------------------------------------------------------------------


def _find_key(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


def _trim(obj: Any, depth: int = 0) -> Any:
    """Обрізати explain для відповіді: без slotBasedPlan, глибина <= 8."""
    if depth > 8:
        return "…"
    if isinstance(obj, dict):
        return {
            k: _trim(v, depth + 1)
            for k, v in obj.items()
            if k not in ("slotBasedPlan", "rejectedPlans", "serverParameters", "command", "$clusterTime", "operationTime")
        }
    if isinstance(obj, list):
        return [_trim(v, depth + 1) for v in obj[:10]]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


# ---------------------------------------------------------------------------
# Сервіс
# ---------------------------------------------------------------------------


class ClusterService:
    """Реальна реалізація (Docker-кластер)."""

    stub = False

    def __init__(self) -> None:
        self.replica_sets = parse_replica_sets(settings.mongo_replica_sets)
        self.mongos_hosts = parse_hosts(settings.mongos_hosts)
        self._direct: dict[str, AsyncIOMotorClient] = {}
        self._rs_clients: dict[str, tuple[AsyncIOMotorClient, _CommentAddressListener]] = {}
        self._rs_warm: set[str] = set()
        self._mongos: AsyncIOMotorClient | None = None
        self._mongos_fast: AsyncIOMotorClient | None = None
        self._topology: dict[str, Any] | None = None
        self._topology_ts = 0.0
        self._topology_lock = asyncio.Lock()
        self._priorities: dict[str, dict[str, float]] = {}
        self._priorities_ts = 0.0
        self._bench_lock = asyncio.Lock()

    @property
    def shard_names(self) -> list[str]:
        return [n for n in self.replica_sets if n != CONFIG_RS]

    # --- клієнти (кешуються) ---

    def _direct_client(self, host: str) -> AsyncIOMotorClient:
        c = self._direct.get(host)
        if c is None:
            c = AsyncIOMotorClient(
                f"mongodb://{host}/",
                directConnection=True,
                serverSelectionTimeoutMS=DIRECT_TIMEOUT_MS,
                connectTimeoutMS=DIRECT_TIMEOUT_MS,
                socketTimeoutMS=5000,
                maxPoolSize=4,
                readPreference="primaryPreferred",
            )
            self._direct[host] = c
        return c

    def _rs_client(self, rs: str) -> tuple[AsyncIOMotorClient, _CommentAddressListener]:
        pair = self._rs_clients.get(rs)
        if pair is None:
            listener = _CommentAddressListener()
            client = AsyncIOMotorClient(
                f"mongodb://{','.join(self.replica_sets[rs])}/",
                replicaSet=rs,
                readPreference=read_preference(settings.mongo_analytics_read_preference).mongos_mode,
                serverSelectionTimeoutMS=3000,
                connectTimeoutMS=2000,
                event_listeners=[listener],
            )
            pair = (client, listener)
            self._rs_clients[rs] = pair
        return pair

    @property
    def mongos(self) -> AsyncIOMotorClient:
        if self._mongos is None:
            self._mongos = AsyncIOMotorClient(
                settings.mongo_uri,
                serverSelectionTimeoutMS=2000,
                connectTimeoutMS=2000,
                retryWrites=True,
                w=write_concern_w(settings.mongo_write_concern),
                journal=settings.mongo_journal,
                readPreference=read_preference(settings.mongo_read_preference).mongos_mode,
            )
        return self._mongos

    @property
    def mongos_fast(self) -> AsyncIOMotorClient:
        """Клієнт mongos з коротким таймаутом — для топології (не має гальмувати)."""
        if self._mongos_fast is None:
            self._mongos_fast = AsyncIOMotorClient(
                settings.mongo_uri,
                serverSelectionTimeoutMS=DIRECT_TIMEOUT_MS,
                connectTimeoutMS=DIRECT_TIMEOUT_MS,
                readPreference="primaryPreferred",
            )
        return self._mongos_fast

    async def shutdown(self) -> None:
        for c in list(self._direct.values()) + [p[0] for p in self._rs_clients.values()]:
            c.close()
        for c in (self._mongos, self._mongos_fast):
            if c is not None:
                c.close()

    # =======================================================================
    # Топологія
    # =======================================================================

    async def topology(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._topology is not None and now - self._topology_ts < TOPOLOGY_CACHE_SEC:
            return self._topology
        async with self._topology_lock:
            if self._topology is not None and time.monotonic() - self._topology_ts < TOPOLOGY_CACHE_SEC:
                return self._topology
            t0 = time.perf_counter()
            try:
                data = await self._compute_topology()
            except Exception as e:  # ніколи не падаємо
                log.exception("cluster.topology: неочікувана помилка")
                data = self._empty_topology(str(e))
            data["took_ms"] = _ms(t0)
            self._topology = data
            self._topology_ts = time.monotonic()
            log.debug("cluster.topology %.1fms", data["took_ms"])
            return data

    def _empty_topology(self, error: str) -> dict[str, Any]:
        return {
            "ts": time.time(),
            "servers": [],
            "replica_sets": [],
            "mongos": [],
            "shards": [],
            "sharded": False,
            "shard_key": None,
            "balancer_running": False,
            "error": error,
        }

    async def _member_status(self, host: str) -> tuple[str, dict | None, dict | None]:
        """(host, replSetGetStatus | None, hello | None). Обидва None => DOWN."""
        client = self._direct_client(host)
        try:
            st = await client.admin.command("replSetGetStatus")
            return host, st, None
        except OperationFailure:
            # Живий, але ще не в RS (NotYetInitialized тощо) — пробуємо hello
            try:
                hello = await client.admin.command("hello")
                return host, None, hello
            except Exception:
                return host, None, None
        except Exception:
            return host, None, None

    async def _rs_priorities(self, statuses: dict[str, tuple]) -> dict[str, dict[str, float]]:
        """Пріоритети членів з replSetGetConfig (кешуються на 30 с)."""
        if self._priorities and time.monotonic() - self._priorities_ts < PRIORITY_CACHE_SEC:
            return self._priorities

        async def one(rs: str) -> tuple[str, dict[str, float]]:
            for host in self.replica_sets[rs]:
                if statuses.get(host, (None, None))[0] is None:
                    continue
                try:
                    cfg = await self._direct_client(host).admin.command("replSetGetConfig")
                    return rs, {m["host"]: m.get("priority", 1) for m in cfg["config"]["members"]}
                except Exception:
                    continue
            return rs, {}

        pairs = await asyncio.gather(*(one(rs) for rs in self.replica_sets))
        result = dict(pairs)
        if all(result.values()):
            self._priorities = result
            self._priorities_ts = time.monotonic()
        return result

    async def _mongos_ping(self, host: str) -> dict[str, Any]:
        client = self._direct_client(host)
        t0 = time.perf_counter()
        try:
            await client.admin.command("ping")
            return {"host": host, "up": True, "ping_ms": _ms(t0)}
        except Exception:
            return {"host": host, "up": False, "ping_ms": None}

    async def _shard_stats(self, rs: str, member_hosts: list[str]) -> dict[str, Any]:
        """Кількість документів / розмір колекції episodes на шарді (пряме читання з члена)."""
        out: dict[str, Any] = {"shard": rs, "docs": None, "size_mb": None, "storage_mb": None, "read_from": None}
        for host in member_hosts:
            try:
                coll = self._direct_client(host)[settings.mongo_db][EPISODES]
                docs = await coll.aggregate([{"$collStats": {"storageStats": {}}}]).to_list(1)
                ss = docs[0]["storageStats"] if docs else {}
                out.update(
                    docs=int(ss.get("count", 0)),
                    size_mb=round(ss.get("size", 0) / 1048576, 2),
                    storage_mb=round(ss.get("storageSize", 0) / 1048576, 2),
                    read_from=host,
                )
                return out
            except OperationFailure as e:
                if e.code == 26:  # NamespaceNotFound — колекції ще немає
                    out.update(docs=0, size_mb=0.0, storage_mb=0.0, read_from=host)
                    return out
                continue
            except Exception:
                continue
        return out

    async def _sharding_meta(self) -> dict[str, Any]:
        """Метадані шардування з config-серверів через mongos (на помилці — що вдалося)."""
        meta: dict[str, Any] = {"sharded": False, "shard_key": None, "chunks": {}, "balancer_running": False}
        try:
            cfg = self.mongos_fast.config
            coll = await cfg.collections.find_one(
                {"_id": f"{settings.mongo_db}.{EPISODES}"}, max_time_ms=1500
            )
            if coll and not coll.get("dropped"):
                meta["sharded"] = True
                meta["shard_key"] = dict(coll.get("key", {}))
                q = {"uuid": coll["uuid"]} if "uuid" in coll else {"ns": coll["_id"]}
                async for g in cfg.chunks.aggregate(
                    [{"$match": q}, {"$group": {"_id": "$shard", "n": {"$sum": 1}}}], maxTimeMS=1500
                ):
                    meta["chunks"][g["_id"]] = g["n"]
        except Exception as e:
            log.debug("cluster.sharding_meta: %s", e)
        try:
            bs = await self.mongos_fast.admin.command("balancerStatus", maxTimeMS=1500)
            meta["balancer_running"] = bool(bs.get("inBalancerRound", False))
        except Exception:
            pass
        return meta

    async def _compute_topology(self) -> dict[str, Any]:
        all_hosts = [h for hosts in self.replica_sets.values() for h in hosts]
        results = await asyncio.gather(*(self._member_status(h) for h in all_hosts))
        statuses = {host: (st, hello) for host, st, hello in results}
        priorities = await self._rs_priorities(statuses)

        servers: dict[str, list[dict[str, Any]]] = {}
        replica_sets: list[dict[str, Any]] = []
        rs_reachable: dict[str, list[str]] = {}

        for rs, hosts in self.replica_sets.items():
            own: dict[str, dict[str, Any]] = {}
            for host in hosts:
                st, hello = statuses[host]
                if st is not None:
                    me = next((m for m in st.get("members", []) if m.get("self")), {})
                    own[host] = {
                        "state": me.get("stateStr", "UNKNOWN"),
                        "uptime_sec": me.get("uptime"),
                        "optime": me.get("optimeDate"),
                    }
                elif hello is not None:
                    own[host] = {"state": "STARTUP" if not hello.get("setName") else "UNKNOWN", "uptime_sec": None, "optime": None}

            primaries = [h for h, o in own.items() if o["state"] == "PRIMARY"]
            primary = primaries[0] if primaries else None
            optimes = [o["optime"] for o in own.values() if isinstance(o["optime"], datetime)]
            ref = own[primary]["optime"] if primary and isinstance(own[primary]["optime"], datetime) else (
                max(optimes) if optimes else None
            )

            up = 0
            for host in hosts:
                o = own.get(host)
                state = o["state"] if o else "DOWN"
                if o and state in UP_STATES:
                    up += 1
                lag = None
                if o and ref is not None and isinstance(o["optime"], datetime):
                    lag = round(max(0.0, (ref - o["optime"]).total_seconds()), 3)
                servers.setdefault(_server_name(host), []).append(
                    {
                        "rs": rs,
                        "host": host,
                        "state": state,
                        "health": 1 if o else 0,
                        "lag_sec": lag,
                        "uptime_sec": o["uptime_sec"] if o else None,
                        "priority": priorities.get(rs, {}).get(host),
                    }
                )
            # Для статистики шарди: спочатку PRIMARY, далі інші живі члени
            rs_reachable[rs] = ([primary] if primary else []) + [h for h in hosts if h in own and h != primary]
            replica_sets.append(
                {
                    "name": rs,
                    "primary": primary,
                    "members_up": up,
                    "members_total": len(hosts),
                    "has_majority": up > len(hosts) / 2,
                    "writable": primary is not None,
                }
            )

        mongos_list, meta, *shard_stats = await asyncio.gather(
            asyncio.gather(*(self._mongos_ping(h) for h in self.mongos_hosts)),
            self._sharding_meta(),
            *(self._shard_stats(rs, rs_reachable.get(rs, [])) for rs in self.shard_names),
        )
        for s in shard_stats:
            s["chunks"] = meta["chunks"].get(s["shard"])

        return {
            "ts": time.time(),
            "servers": [
                {"name": name, "up": any(m["health"] for m in members), "members": members}
                for name, members in sorted(servers.items())
            ],
            "replica_sets": replica_sets,
            "mongos": list(mongos_list),
            "shards": shard_stats,
            "sharded": meta["sharded"],
            "shard_key": meta["shard_key"],
            "balancer_running": meta["balancer_running"],
        }

    # =======================================================================
    # Map-reduce по шардах
    # =======================================================================

    async def _warm_rs_client(self, rs: str, client: AsyncIOMotorClient) -> None:
        """Щойно створений клієнт ще не знає SECONDARY-членів -> secondaryPreferred
        пішов би на PRIMARY. Чекаємо (до ~1.5 с), поки драйвер виявить secondary."""
        if rs in self._rs_warm:
            return
        self._rs_warm.add(rs)
        try:
            await client.admin.command("ping")
        except Exception:
            return
        for _ in range(30):
            sds = client.delegate.topology_description.server_descriptions().values()
            if any(sd.server_type_name == "RSSecondary" for sd in sds):
                return
            await asyncio.sleep(0.05)

    async def _map_on_shard(self, rs: str, metric: str) -> dict[str, Any]:
        # УВАГА: читаємо локальну колекцію шарди напряму (не через mongos), тож
        # під час міграції чанків тут можуть бути orphan-документи (копії, які
        # ще/вже не належать шарді). З hashed-ключем і pre-split міграцій майже
        # немає; фільтр orphan-ів не потрібен — розбіжність покаже поле check.
        client, listener = self._rs_client(rs)
        await self._warm_rs_client(rs, client)
        comment = f"mr-{metric}-{rs}-{uuid.uuid4().hex[:8]}"
        pipeline = [{"$facet": {"groups": _MAP_PIPELINES[metric], "n": [{"$count": "n"}]}}]
        t0 = time.perf_counter()
        try:
            docs = await client[settings.mongo_db][EPISODES].aggregate(
                pipeline, comment=comment, maxTimeMS=30000
            ).to_list(1)
            took = _ms(t0)
            facet = docs[0] if docs else {"groups": [], "n": []}
            address = listener.addresses.pop(comment, None)
            host = f"{address[0]}:{address[1]}" if address else None
            read_from = "UNKNOWN"
            if address:
                sd = client.delegate.topology_description.server_descriptions().get(address)
                if sd is not None:
                    read_from = _SERVER_TYPE_TO_STATE.get(sd.server_type_name, sd.server_type_name)
            return {
                "shard": rs,
                "host": host,
                "read_from": read_from,
                "docs_scanned": facet["n"][0]["n"] if facet["n"] else 0,
                "took_ms": took,
                "partial": _groups_to_partial(metric, facet["groups"]),
            }
        except Exception as e:
            listener.addresses.pop(comment, None)
            log.warning("cluster.mapreduce: шарда %s недоступна: %s", rs, e)
            return {
                "shard": rs,
                "host": None,
                "read_from": None,
                "docs_scanned": 0,
                "took_ms": _ms(t0),
                "partial": {},
                "error": str(e)[:300],
            }

    async def mapreduce(self, metric: str) -> dict[str, Any]:
        if metric not in _MAP_PIPELINES:
            raise ValueError(f"unknown metric {metric}")
        t_all = time.perf_counter()
        # MAP — паралельно на всіх шардах
        maps = await asyncio.gather(*(self._map_on_shard(rs, metric) for rs in self.shard_names))
        # REDUCE — у Python
        t_red = time.perf_counter()
        reduced = _reduce(metric, [m["partial"] for m in maps])
        reduce_ms = _ms(t_red)
        total_ms = _ms(t_all)

        # CHECK — той самий агрегат одним запитом через mongos
        check: dict[str, Any] = {"mongos_aggregate_ms": None, "equal": None}
        t_chk = time.perf_counter()
        try:
            coll = self.mongos[settings.mongo_db][EPISODES].with_options(
                read_preference=read_preference(settings.mongo_analytics_read_preference)
            )
            groups = await coll.aggregate(_MAP_PIPELINES[metric], maxTimeMS=30000).to_list(None)
            via_mongos = _reduce(metric, [_groups_to_partial(metric, groups)])
            check = {"mongos_aggregate_ms": _ms(t_chk), "equal": via_mongos == reduced}
        except Exception as e:
            check = {"mongos_aggregate_ms": _ms(t_chk), "equal": None, "error": str(e)[:300]}

        for m in maps:
            m["partial"] = _present(metric, m["partial"])
        return {
            "metric": metric,
            "map": maps,
            "reduce": {"took_ms": reduce_ms, "result": _present(metric, reduced)},
            "total_ms": total_ms,
            "complete": all("error" not in m for m in maps),
            "check": check,
        }

    # =======================================================================
    # Explain: targeted vs scatter-gather
    # =======================================================================

    async def explain(self, kind: str, show_id: str | None, year: int | None) -> dict[str, Any]:
        db = self.mongos[settings.mongo_db]
        if kind == "targeted":
            if not show_id:
                doc = await db[EPISODES].find_one({}, {"_id": 0, "show_id": 1})
                show_id = doc["show_id"] if doc else "show_0001"
            query: dict[str, Any] = {"show_id": show_id}
        else:
            query = {"year": int(year) if year else 2024}

        t0 = time.perf_counter()
        res = await db.command(
            {"explain": {"find": EPISODES, "filter": query}, "verbosity": "executionStats"}
        )
        took = _ms(t0)
        qp = res.get("queryPlanner", {})
        wp = qp.get("winningPlan", {})
        es = res.get("executionStats", {})
        per_shard = [
            {
                "shard": s.get("shardName"),
                "n_returned": s.get("nReturned"),
                "docs_examined": s.get("totalDocsExamined"),
                "keys_examined": s.get("totalKeysExamined"),
                "took_ms": s.get("executionTimeMillis"),
            }
            for s in es.get("executionStages", {}).get("shards", [])
        ]
        return {
            "kind": kind,
            "query": query,
            "stage": wp.get("stage"),
            "shards": [s.get("shardName") for s in wp.get("shards", [])],
            "n_returned": es.get("nReturned"),
            "docs_examined": es.get("totalDocsExamined"),
            "keys_examined": es.get("totalKeysExamined"),
            "took_ms": es.get("executionTimeMillis"),
            "roundtrip_ms": took,
            "index": _find_key(wp, "indexName"),
            "per_shard": per_shard,
            "raw": _trim({"queryPlanner": {"winningPlan": wp}, "executionStats": {
                k: v for k, v in es.items() if k != "executionStages"
            } | {"shards": per_shard}}),
        }

    # =======================================================================
    # Бенчмарк запису: 1 шарда vs 3 шарди
    # =======================================================================

    @staticmethod
    def _bench_docs(n: int) -> list[dict[str, Any]]:
        topics = ["ml", "science", "psychology", "history", "startups", "cinema"]
        return [
            {
                "episode_id": f"bench_{i:06d}",
                "show_id": f"show_{i % 200:04d}",
                "title": f"Bench episode {i}",
                "description": "Синтетичний документ для порівняння швидкості запису " * 3,
                "topics": [topics[i % len(topics)]],
                "year": 2018 + i % 7,
                "duration_sec": 600 + (i * 37) % 5400,
                "published": f"20{18 + i % 7}-0{1 + i % 9}-1{i % 10}",
            }
            for i in range(n)
        ]

    async def _ensure_bench_sharded(self) -> None:
        ns = f"{settings.mongo_db}.{BENCH_SHARDED}"
        meta = await self.mongos.config.collections.find_one({"_id": ns})
        if meta and not meta.get("dropped"):
            return
        try:
            await self.mongos.admin.command("enableSharding", settings.mongo_db)
        except OperationFailure:
            pass
        await self.mongos.admin.command("shardCollection", ns, key=SHARD_KEY)
        log.info("cluster.bench: %s шардовано по %s", ns, SHARD_KEY)

    async def _bench_insert(self, coll, n: int, batch: int, concurrency: int) -> float:
        docs = self._bench_docs(n)
        batches = [docs[i : i + batch] for i in range(0, n, batch)]
        sem = asyncio.Semaphore(concurrency)

        async def one(b: list[dict[str, Any]]) -> None:
            async with sem:
                await coll.insert_many(b, ordered=False)

        t0 = time.perf_counter()
        await asyncio.gather(*(one(b) for b in batches))
        return (time.perf_counter() - t0) * 1000

    async def _per_shard_counts(self, coll) -> dict[str, int]:
        out: dict[str, int] = {}
        async for d in coll.aggregate([{"$collStats": {"storageStats": {}}}]):
            out[d.get("shard", "?")] = int(d["storageStats"].get("count", 0))
        return dict(sorted(out.items()))

    async def shard_write_bench(self, n: int, batch: int, concurrency: int = 1) -> dict[str, Any]:
        n = max(1, min(int(n), 50_000))
        batch = max(1, min(int(batch), 5_000))
        concurrency = max(1, min(int(concurrency), 16))
        async with self._bench_lock:
            db = self.mongos[settings.mongo_db]
            single, sharded = db[BENCH_SINGLE], db[BENCH_SHARDED]
            await self._ensure_bench_sharded()
            # bench_single НЕ шардована => живе лише на primary-шарді бази
            await single.drop()
            await sharded.delete_many({})
            await single.create_index([("show_id", ASCENDING)])

            single_ms = await self._bench_insert(single, n, batch, concurrency)
            sharded_ms = await self._bench_insert(sharded, n, batch, concurrency)

            distribution = await self._per_shard_counts(sharded)
            single_dist = await self._per_shard_counts(single)

            # Прибирання: дані видаляємо, визначення шардованої колекції лишаємо
            await single.drop()
            await sharded.delete_many({})

        single_dps = n / (single_ms / 1000) if single_ms else 0.0
        sharded_dps = n / (sharded_ms / 1000) if sharded_ms else 0.0
        result = {
            "n": n,
            "batch": batch,
            "concurrency": concurrency,
            "write_concern": {"w": settings.mongo_write_concern, "j": settings.mongo_journal},
            "single": {
                "collection": BENCH_SINGLE,
                "shards": len(single_dist) or 1,
                "shard": next(iter(single_dist), None),
                "took_ms": round(single_ms, 1),
                "docs_per_sec": round(single_dps, 1),
            },
            "sharded": {
                "collection": BENCH_SHARDED,
                "shards": sum(1 for v in distribution.values() if v > 0),
                "took_ms": round(sharded_ms, 1),
                "docs_per_sec": round(sharded_dps, 1),
            },
            "speedup": round(sharded_dps / single_dps, 2) if single_dps else None,
            "distribution": distribution,
        }
        log.info(
            "cluster.bench n=%d batch=%d: single %.0f docs/s, sharded %.0f docs/s (x%s)",
            n, batch, single_dps, sharded_dps, result["speedup"],
        )
        return result


# ---------------------------------------------------------------------------
# Стаб (USE_STUBS=true): статичні приклади правильної форми
# ---------------------------------------------------------------------------


class ClusterServiceStub:
    stub = True

    _LAYOUT = {
        "shard1RS": [("mongo-node-a:27101", 1), ("mongo-node-b:27101", 2), ("mongo-node-d:27101", 1)],
        "shard2RS": [("mongo-node-a:27102", 1), ("mongo-node-b:27102", 1), ("mongo-node-c:27102", 2)],
        "shard3RS": [("mongo-node-a:27103", 1), ("mongo-node-c:27103", 1), ("mongo-node-d:27103", 2)],
        "configRS": [("mongo-node-b:27019", 1), ("mongo-node-c:27019", 1), ("mongo-node-d:27019", 1)],
    }

    async def shutdown(self) -> None:
        pass

    async def topology(self) -> dict[str, Any]:
        servers: dict[str, list[dict[str, Any]]] = {}
        replica_sets = []
        for rs, members in self._LAYOUT.items():
            primary = max(members, key=lambda m: m[1])[0] if rs != "configRS" else members[0][0]
            for host, prio in members:
                servers.setdefault(_server_name(host), []).append(
                    {
                        "rs": rs,
                        "host": host,
                        "state": "PRIMARY" if host == primary else "SECONDARY",
                        "health": 1,
                        "lag_sec": 0.0,
                        "uptime_sec": 3600,
                        "priority": prio,
                    }
                )
            replica_sets.append(
                {"name": rs, "primary": primary, "members_up": 3, "members_total": 3,
                 "has_majority": True, "writable": True}
            )
        return {
            "ts": time.time(),
            "servers": [{"name": n, "up": True, "members": m} for n, m in sorted(servers.items())],
            "replica_sets": replica_sets,
            "mongos": [
                {"host": "mongos-1:27017", "up": True, "ping_ms": 0.9},
                {"host": "mongos-2:27017", "up": True, "ping_ms": 1.1},
            ],
            "shards": [
                {"shard": "shard1RS", "docs": 16500, "size_mb": 120.5, "storage_mb": 40.1, "read_from": "mongo-node-b:27101", "chunks": 2},
                {"shard": "shard2RS", "docs": 17100, "size_mb": 124.9, "storage_mb": 41.7, "read_from": "mongo-node-c:27102", "chunks": 2},
                {"shard": "shard3RS", "docs": 16400, "size_mb": 119.8, "storage_mb": 39.9, "read_from": "mongo-node-d:27103", "chunks": 2},
            ],
            "sharded": True,
            "shard_key": {"show_id": "hashed"},
            "balancer_running": False,
            "took_ms": 0.1,
            "stub": True,
        }

    async def mapreduce(self, metric: str) -> dict[str, Any]:
        if metric not in _MAP_PIPELINES:
            raise ValueError(f"unknown metric {metric}")
        if metric == "duration":
            partials = [
                {"ml": {"sum": 9_000_000, "count": 3000}, "science": {"sum": 8_400_000, "count": 2900}},
                {"ml": {"sum": 9_300_000, "count": 3100}, "science": {"sum": 8_200_000, "count": 2800}},
                {"ml": {"sum": 8_700_000, "count": 2900}, "science": {"sum": 9_000_000, "count": 3000}},
            ]
        elif metric == "years":
            partials = [{"2023": 5400, "2024": 5600}, {"2023": 5500, "2024": 5700}, {"2023": 5300, "2024": 5500}]
        elif metric == "guests":
            partials = [{"Юлія Олійник": 120, "Дарина Бондаренко": 98}, {"Юлія Олійник": 110, "Дарина Бондаренко": 105},
                        {"Юлія Олійник": 130, "Дарина Бондаренко": 90}]
        else:
            partials = [{"ml": 3000, "science": 2900}, {"ml": 3100, "science": 2800}, {"ml": 2900, "science": 3000}]
        maps = [
            {"shard": rs, "host": host, "read_from": "SECONDARY", "docs_scanned": 16500 + i * 300,
             "took_ms": 40.2 + i * 3, "partial": _present(metric, p)}
            for i, (rs, host, p) in enumerate(
                zip(["shard1RS", "shard2RS", "shard3RS"],
                    ["mongo-node-a:27101", "mongo-node-a:27102", "mongo-node-c:27103"], partials)
            )
        ]
        return {
            "metric": metric,
            "map": maps,
            "reduce": {"took_ms": 0.3, "result": _present(metric, _reduce(metric, partials))},
            "total_ms": 45.0,
            "complete": True,
            "check": {"mongos_aggregate_ms": 60.0, "equal": True},
            "stub": True,
        }

    async def explain(self, kind: str, show_id: str | None, year: int | None) -> dict[str, Any]:
        targeted = kind == "targeted"
        return {
            "kind": kind,
            "query": {"show_id": show_id or "show_0001"} if targeted else {"year": year or 2024},
            "stage": "SINGLE_SHARD" if targeted else "SHARD_MERGE",
            "shards": ["shard2RS"] if targeted else ["shard1RS", "shard2RS", "shard3RS"],
            "n_returned": 250 if targeted else 16000,
            "docs_examined": 250 if targeted else 16000,
            "keys_examined": 250 if targeted else 16000,
            "took_ms": 3 if targeted else 35,
            "roundtrip_ms": 5.0 if targeted else 40.0,
            "index": "show_id_1" if targeted else "year_1",
            "per_shard": [],
            "raw": {},
            "stub": True,
        }

    async def shard_write_bench(self, n: int, batch: int, concurrency: int = 1) -> dict[str, Any]:
        n = max(1, min(int(n), 50_000))
        third = n // 3
        return {
            "n": n,
            "batch": batch,
            "concurrency": concurrency,
            "single": {"collection": BENCH_SINGLE, "shards": 1, "shard": "shard1RS", "took_ms": 2100.0, "docs_per_sec": 2380.0},
            "sharded": {"collection": BENCH_SHARDED, "shards": 3, "took_ms": 1300.0, "docs_per_sec": 3850.0},
            "speedup": 1.62,
            "distribution": {"shard1RS": third, "shard2RS": n - 2 * third, "shard3RS": third},
            "stub": True,
        }


# ---------------------------------------------------------------------------
# Dependency (ліниво створений синглтон)
# ---------------------------------------------------------------------------

_service: ClusterService | ClusterServiceStub | None = None


async def get_cluster_service() -> ClusterService | ClusterServiceStub:
    global _service
    if _service is None:
        _service = ClusterServiceStub() if settings.use_stubs else ClusterService()
    return _service

