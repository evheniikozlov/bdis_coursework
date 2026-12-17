"""CQRS — сторона читання (Queries).

Контролери (routers/*) викликають лише ці методи. Кожен виклик БД
обгортається _timed(): метрика латентності за джерелом (redis / elastic /
mongo / neo4j), переклад помилок доступності у ComponentUnavailable (→ 503)
і DEBUG-лог. Кожна операція читання цілком — у metrics.record_read().

Пошук (найважливіший сценарій):
  normalize → Redis GET (якщо Redis лежить — пропускаємо, degraded)
    HIT  → source="redis"
    MISS → Elasticsearch (якщо ES лежить → MongoDB regex, source="mongo-fallback",
           degraded=True, результат НЕ кешується) → SETEX ttl
  → історія запитів (status "Знайдено"/"Пусто"/"Помилка") → лічильники.
"""

from __future__ import annotations

import asyncio
import math
import logging
import time
from typing import Any, Awaitable, Callable, TypeVar

from app.application.cache import request_filters, search_cache_key
from app.config import settings
from app.core.errors import CircuitBreaker, ComponentUnavailable, classify_unavailable
from app.core.metrics import metrics
from app.core.text import normalize_query
from app.models.common import PaginatedResponse
from app.models.episode import EpisodeCard, EpisodeListItem
from app.models.person import PersonDetail
from app.models.search import SearchRequest, SearchResponse, Suggestion
from app.models.show import ShowDetail
from app.models.stats import CacheStats

log = logging.getLogger("app.application.queries")
search_log = logging.getLogger("app.application.search")

T = TypeVar("T")

REDIS_TIMEOUT = 1.0
GRAPH_CACHE_TTL_SEC = 30  # «свіжість» агрегату графа
GRAPH_STALE_TTL_SEC = 300  # скільки застаріле значення ще можна віддавати, поки йде фонове оновлення
STATUS_FOUND = "Знайдено"
STATUS_EMPTY = "Пусто"
STATUS_ERROR = "Помилка"


class Queries:
    def __init__(self, provider: Any, outbox: Any = None) -> None:
        self._p = provider
        self._outbox = outbox
        self._graph_inflight: dict[str, asyncio.Future] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        # Якщо ES впав — кілька секунд одразу йдемо у fallback (без таймаутів)
        self.es_breaker = CircuitBreaker("elastic-search", cooldown=2.0, max_cooldown=10.0)
        self._last_degraded_log = 0.0

    # ------------------------------------------------------------------ utils

    async def _timed(self, source: str, aw: Awaitable[T], op: str = "", record: bool = True) -> T:
        t0 = time.perf_counter()
        try:
            result = await aw
        except ComponentUnavailable:
            raise
        except Exception as e:
            comp = classify_unavailable(e, default=source)
            if comp is not None:
                raise ComponentUnavailable(comp, f"{comp} недоступний: {e.__class__.__name__}: {e}"[:300]) from e
            raise
        ms = (time.perf_counter() - t0) * 1000
        if record:
            metrics.record_source(source, ms)
        if source == "mongo" and log.isEnabledFor(logging.DEBUG):
            log.debug("mongo.%s %.1fms", op or "read", ms)
        return result

    async def _read(self, aw: Awaitable[T]) -> T:
        """Одна операція читання цілком → metrics.read (rps / p50 / p95 / p99)."""
        t0 = time.perf_counter()
        ok = True
        try:
            return await aw
        except Exception:
            ok = False
            raise
        finally:
            metrics.record_read((time.perf_counter() - t0) * 1000, ok)

    def _log_degraded(self, msg: str, *args: Any) -> None:
        now = time.monotonic()
        if now - self._last_degraded_log > 5:
            self._last_degraded_log = now
            log.warning(msg, *args)

    # ----------------------------------------------------------------- search

    async def search(self, request: SearchRequest, origin: str = "user") -> SearchResponse:
        return await self._read(self._search(request, origin))

    async def _search(self, request: SearchRequest, origin: str) -> SearchResponse:
        t0 = time.perf_counter()
        normalized = normalize_query(request.query)
        degraded = False
        epoch = 0
        cached: Any = None
        redis = await self._p.try_get("redis")

        if redis is not None:
            try:
                epoch = await asyncio.wait_for(redis.get_epoch(), REDIS_TIMEOUT)
                key = search_cache_key(epoch, request, normalized)
                cached = await self._timed("redis", asyncio.wait_for(redis.get_json(key), REDIS_TIMEOUT))
            except Exception as e:
                self._log_degraded("Redis недоступний для кешу (%s) — пошук без кешу", e.__class__.__name__)
                redis = None
                degraded = True
        else:
            degraded = True
        key = search_cache_key(epoch, request, normalized)

        source = "redis"
        if cached is not None:
            resp = SearchResponse.model_validate(cached)
            if log.isEnabledFor(logging.DEBUG):
                log.debug("redis.get hit %s", key)
        else:
            try:
                resp, source = await self._search_backend(request)
            except ComponentUnavailable:
                await self._after_search(redis, request, normalized, None, STATUS_ERROR, "none",
                                         (time.perf_counter() - t0) * 1000, origin, hit=None)
                raise
            if source != "elastic":
                degraded = True
            elif redis is not None:
                try:
                    await asyncio.wait_for(
                        redis.set_json(key, resp.model_dump(mode="json"), ttl=settings.cache_ttl_sec), REDIS_TIMEOUT
                    )
                except Exception as e:
                    self._log_degraded("Не вдалося записати кеш у Redis: %s", e.__class__.__name__)

        took_ms = round((time.perf_counter() - t0) * 1000, 2)
        resp = resp.model_copy(update={
            "source": source,
            "took_ms": took_ms,
            "normalized_query": normalized,
            "cache_key": key,
            "cache_epoch": epoch,
            "degraded": degraded,
        })
        status = STATUS_FOUND if resp.total > 0 else STATUS_EMPTY
        await self._after_search(redis, request, normalized, resp.total, status, source, took_ms, origin,
                                 hit=(cached is not None) if redis is not None else None)
        return resp

    async def _search_backend(self, request: SearchRequest) -> tuple[SearchResponse, str]:
        """Elasticsearch, а якщо він недоступний — деградований пошук у MongoDB."""
        if self.es_breaker.allow():
            try:
                es = await self._p.elastic()
                resp = await self._timed("elastic", es.search(request))
                self.es_breaker.record_success()
                return resp, "elastic"
            except Exception as e:
                if isinstance(e, ComponentUnavailable) or classify_unavailable(e, "elastic"):
                    self.es_breaker.record_failure()
                self._log_degraded("Elasticsearch недоступний (%s) — fallback на MongoDB", e.__class__.__name__)
        try:
            mongo = await self._p.mongo()
            resp = await self._timed("mongo", mongo.fallback_search(request), op="fallback_search")
            return resp, "mongo-fallback"
        except Exception as e:
            log.error("Пошук неможливий: Elasticsearch і MongoDB недоступні (%s)", e)
            raise ComponentUnavailable("elastic", "Elasticsearch і MongoDB недоступні — пошук неможливий") from e

    async def _after_search(
        self, redis: Any, request: SearchRequest, normalized: str, total: int | None,
        status: str, source: str, took_ms: float, origin: str, hit: bool | None,
    ) -> None:
        item = {
            "query": request.query,
            "normalized": normalized,
            "filters": request_filters(request),
            "total": total or 0,
            "status": status,
            "source": source,
            "took_ms": took_ms,
            "ts": round(time.time(), 3),
            "origin": origin,
        }
        lg = search_log.info if origin == "user" else search_log.debug
        lg("search q=%r norm=%r status=%s source=%s total=%s %.1fms origin=%s",
           request.query, normalized, status, source, total, took_ms, origin)
        if hit is not None:
            metrics.record_cache(hit)
        if redis is None:
            return
        stats = {"total_queries": 1}
        if hit is not None:
            stats["cache_hits" if hit else "cache_misses"] = 1
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    redis.push_recent_query(item, limit=settings.recent_queries_limit),
                    redis.incr_stats(stats),
                ),
                REDIS_TIMEOUT,
            )
        except Exception:
            pass

    async def recent_queries(self, limit: int = 50, origin: str = "user") -> list[dict[str, Any]]:
        redis = await self._p.redis()
        return await self._timed("redis", redis.get_recent_queries(limit=limit, origin=origin), record=False)

    async def suggest(self, prefix: str, field: str = "title") -> list[Suggestion]:
        es = await self._p.elastic()
        return await self._read(self._timed("elastic", es.suggest(prefix, field=field)))

    # ---------------------------------------------------------------- catalog

    async def list_episodes(
        self,
        topic: str | None = None,
        year: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[EpisodeListItem]:
        mongo = await self._p.mongo()

        async def es_total() -> int | None:
            # Точний total каталогу — з Elasticsearch (ті самі поля, filter-контекст, мілісекунди);
            # count у MongoDB обмежено «200+», бо на 2 млн документів він читає їх з диска.
            # Без ES (або на стабах) — лишається наближений total з MongoDB.
            es = await self._p.try_get("elastic")
            if es is None or not hasattr(es, "count_filtered") or not self.es_breaker.allow():
                return None
            try:
                return await asyncio.wait_for(
                    es.count_filtered(topic, year, min_duration, max_duration), 1.5)
            except Exception:
                return None

        resp, total = await asyncio.gather(
            self._read(self._timed("mongo", mongo.list_episodes(
                topic=topic, year=year, min_duration=min_duration, max_duration=max_duration,
                page=page, page_size=page_size,
            ), op="list_episodes")),
            es_total(),
        )
        if total is not None and not resp.partial:
            resp.total = total
            resp.total_capped = False
            resp.pages = max(1, math.ceil(total / max(1, page_size)))
        return resp

    async def get_episode(self, episode_id: str) -> EpisodeCard | None:
        mongo = await self._p.mongo()
        return await self._read(self._timed("mongo", mongo.get_episode(episode_id), op="get_episode"))

    async def get_show(self, show_id: str) -> ShowDetail | None:
        mongo = await self._p.mongo()
        return await self._read(self._timed("mongo", mongo.get_show(show_id), op="get_show"))

    async def count_by_topic(self) -> dict[str, int]:
        async def load() -> dict[str, int]:
            mongo = await self._p.mongo()
            return await self._read(self._timed("mongo", mongo.count_by_topic(), op="count_by_topic"))
        return await self.swr_cached("agg:count_by_topic", load)

    async def avg_duration_by_topic(self) -> dict[str, float]:
        async def load() -> dict[str, float]:
            mongo = await self._p.mongo()
            return await self._read(self._timed("mongo", mongo.avg_duration_by_topic(), op="avg_duration"))
        return await self.swr_cached("agg:avg_duration", load)

    # ------------------------------------------------------------------ graph

    async def _neo(self, name: str, *args: Any, **kwargs: Any) -> Any:
        neo = await self._p.neo4j()
        return await self._read(self._timed("neo4j", getattr(neo, name)(*args, **kwargs), op=name))

    async def person(self, person_id: str, offset: int = 0, limit: int = 100) -> PersonDetail | None:
        return await self._neo("get_person_detail", person_id, offset=offset, limit=limit)

    async def guest_appearances(self, person_id: str) -> list[dict[str, Any]]:
        return await self._neo("get_guest_appearances", person_id)

    async def recommend_by_topic(self, show_id: str, limit: int = 5) -> list[dict[str, Any]]:
        return await self._neo("recommend_by_topic", show_id, limit=limit)

    async def recommend_by_guest(self, episode_id: str, limit: int = 5) -> list[dict[str, Any]]:
        return await self._neo("recommend_by_guest", episode_id, limit=limit)

    async def collaboration_graph(self, person_id: str, depth: int = 2) -> dict[str, Any]:
        return await self._neo("collaboration_graph", person_id, depth=depth)

    async def search_persons(self, name: str, limit: int = 20) -> list[dict[str, Any]]:
        return await self._neo("search_persons", name, limit=limit)

    async def common_guests(self, show1: str, show2: str) -> list[dict[str, Any]]:
        return await self._neo("common_guests", show1, show2)

    async def shortest_path(self, person1: str, person2: str) -> dict[str, Any]:
        return await self._neo("shortest_path", person1, person2)

    async def _neo_cached(self, key: str, name: str, *args: Any, **kwargs: Any) -> Any:
        """Важкі агрегати по всьому графу (топ гостей, список шоу) — див. swr_cached."""
        return await self.swr_cached(key, lambda: self._neo(name, *args, **kwargs))

    async def swr_cached(self, key: str, loader: Callable[[], Awaitable[Any]]) -> Any:
        """Важкі агрегати (граф, map-reduce і агрегації MongoDB): stale-while-revalidate + single-flight.

        - Значення в Redis зберігається з міткою часу і живе GRAPH_STALE_TTL_SEC (5 хв).
        - Свіже (молодше GRAPH_CACHE_TTL_SEC = 30 с) → віддаємо.
        - Застаріле → віддаємо одразу, а оновлення запускаємо у фоні (агрегат над 1,5 млн вузлів
          рахується ~3 с — користувач не має цього чекати раз на 30 с).
        - Немає зовсім (холодний старт) → рахуємо; паралельні запити того ж ключа чекають ОДИН
          запит до Neo4j (single-flight). Без цього після закінчення TTL десятки одночасних агрегацій
          вичерпували пам'ять транзакцій Neo4j (MemoryPoolOutOfMemoryError → 500).
        Ключ НЕ залежить від епохи пошукового кешу (інвалідація кожні 5 с звела б кеш нанівець).
        Redis недоступний → прямо в джерело (кеш — лише прискорення).
        Для MongoDB те саме: map-reduce і агрегації по 2 млн документів під записом займали 27–39 с,
        насичували диск, і паралельні пошуки падали з MaxTimeMSExpired.
        """
        redis = await self._p.try_get("redis")
        if redis is not None:
            try:
                cached = await self._timed("redis", asyncio.wait_for(redis.get_json(key), REDIS_TIMEOUT),
                                           op="graph_cache")
            except Exception as e:
                self._log_degraded("Redis недоступний для кешу графа (%s)", e.__class__.__name__)
                redis, cached = None, None
            if isinstance(cached, dict) and "t" in cached and "v" in cached:
                if time.time() - cached["t"] < GRAPH_CACHE_TTL_SEC:
                    return cached["v"]
                if key not in self._graph_inflight:  # застаріле: оновити у фоні, віддати старе
                    task = asyncio.create_task(self._swr_refresh(redis, key, loader))
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_done)
                return cached["v"]
        return await self._swr_refresh(redis, key, loader)

    def _bg_done(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self._log_degraded("Фонове оновлення кешу графа не вдалося: %s", task.exception().__class__.__name__)

    async def _swr_refresh(self, redis: Any, key: str, loader: Callable[[], Awaitable[Any]]) -> Any:
        """Один запит до джерела на ключ (single-flight) + запис у Redis з міткою часу."""
        inflight = self._graph_inflight
        fut = inflight.get(key)
        if fut is not None:
            return await asyncio.shield(fut)
        fut = asyncio.get_running_loop().create_future()
        inflight[key] = fut
        try:
            result = await loader()
            fut.set_result(result)
        except asyncio.CancelledError:
            fut.cancel()
            raise
        except Exception as e:
            fut.set_exception(e)
            fut.exception()  # позначити як «отримане», щоб не було попередження, якщо ніхто не чекав
            raise
        finally:
            inflight.pop(key, None)
        if redis is not None:
            try:
                await asyncio.wait_for(
                    redis.set_json(key, {"t": time.time(), "v": result}, ttl=GRAPH_STALE_TTL_SEC), REDIS_TIMEOUT)
            except Exception as e:
                self._log_degraded("Не вдалося записати кеш графа: %s", e.__class__.__name__)
        return result

    async def top_guests(self, limit: int = 20) -> list[dict[str, Any]]:
        return await self._neo_cached(f"graph:top_guests:{limit}", "top_guests", limit=limit)

    async def list_shows(self, topic: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return await self._neo_cached(f"graph:shows:{topic or ''}:{limit}", "list_shows", topic=topic, limit=limit)

    # ------------------------------------------------------------------ stats

    async def _safe(self, component: str, method: str, default: Any, timeout: float = 2.0) -> Any:
        try:
            svc = await self._p.get(component)
            return await asyncio.wait_for(getattr(svc, method)(), timeout)
        except Exception as e:
            self._log_degraded("%s недоступний для статистики (%s)", component, e.__class__.__name__)
            return default

    async def system_counts(self) -> dict[str, Any]:
        """Лічильники всіх БД паралельно; недоступна БД → нулі (ендпоінт не падає)."""
        mongo_count, elastic_count, neo4j_nodes, cache_stats, speed = await asyncio.gather(
            self._safe("mongo", "total_count", 0),
            self._safe("elastic", "total_indexed", 0),
            self._safe("neo4j", "total_nodes", {"persons": 0, "episodes": 0, "shows": 0}),
            self._safe("redis", "get_stats", CacheStats()),
            self._safe("redis", "get_generator_speed", None, timeout=1.0),
        )
        return {
            "mongo_count": mongo_count,
            "elastic_count": elastic_count,
            "neo4j_nodes": neo4j_nodes,
            "cache": cache_stats,
            "speed": speed,
        }

    async def cache_info(self) -> dict[str, Any]:
        """Стан кешу для /api/metrics/live: hits/misses (Redis), к-сть ключів, епоха."""
        redis = await self._p.try_get("redis")
        if redis is None:
            return {"available": False}
        try:
            stats, keys, epoch = await asyncio.wait_for(
                asyncio.gather(redis.get_stats(), redis.cache_keys_count(), redis.get_epoch()), 1.5
            )
            return {"available": True, "hits": stats.cache_hits, "misses": stats.cache_misses,
                    "hit_rate": round(stats.hit_rate, 3), "keys": keys, "epoch": epoch}
        except Exception:
            return {"available": False}

    async def health_deep(self) -> dict[str, Any]:
        """Паралельний пінг усіх 4 компонентів з таймаутом."""

        async def check(component: str) -> dict[str, Any]:
            t0 = time.perf_counter()
            try:
                svc = await self._p.get(component)
                ms = await asyncio.wait_for(svc.ping(), 2.0)
                detail = ""
                if component == "mongo":
                    detail = ",".join(h.split(":")[0] for h in settings.mongos_hosts.split(",") if h)
                elif component == "elastic":
                    detail = await svc.cluster_status()
                return {"up": True, "ping_ms": round(float(ms), 2), "detail": detail}
            except Exception as e:
                msg = getattr(e, "detail", None) or f"{e.__class__.__name__}: {e}"
                return {"up": False, "ping_ms": round((time.perf_counter() - t0) * 1000, 2), "detail": str(msg)[:200]}

        names = ("mongo", "elastic", "neo4j", "redis")
        results = await asyncio.gather(*(check(c) for c in names))
        components = dict(zip(names, results))
        up = [c for c, r in components.items() if r["up"]]
        if len(up) == len(names):
            overall = "ok"
        elif not components["mongo"]["up"] and not components["elastic"]["up"]:
            overall = "down"  # немає ні джерела правди, ні пошуку
        else:
            overall = "degraded"
        # файли, що мають записуватись: лог-файл (stdout і буфер UI працюють завжди)
        from app.core.resilient_file import file_handlers
        files = {"logfile": [h.status() for h in file_handlers()]}
        return {"overall": overall, "components": components, "files": files}
