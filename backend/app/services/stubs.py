"""In-memory стаби всіх сервісів.

Дозволяють запустити бекенд без Docker та реальних БД.
USE_STUBS=true в .env активує ці реалізації.

Ін'єкція збоїв (для тестів відмовостійкості): у кожного стаба є
  stub.down = True        — усі виклики кидають StubUnavailableError (ConnectionError)
  stub.fail_next = K      — наступні K викликів падають, далі все працює
  stub.delay = 0.05       — штучна затримка кожного виклику (сек)
StubUnavailableError має атрибут component → HTTP 503 з правильним компонентом.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import json
import math
import re
import time
from collections import deque
from typing import Any, AsyncIterator

from app.core.text import normalize_query as _normalize, tokenize

from app.models.common import PaginatedResponse
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.person import PersonDetail
from app.models.search import SearchHit, SearchRequest, SearchResponse, Suggestion
from app.models.show import ShowDetail
from app.models.stats import CacheStats

from .base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase

log = logging.getLogger(__name__)


class StubUnavailableError(ConnectionError):
    """Імітація недоступної БД."""

    def __init__(self, component: str) -> None:
        self.component = component
        super().__init__(f"STUB: {component} недоступний")


_NO_FAULT = {"startup", "shutdown", "normalize_query"}


def _wrap_async(fn):
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        await self._fault()
        return await fn(self, *args, **kwargs)

    return wrapper


def _wrap_asyncgen(fn):
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        await self._fault()
        async for item in fn(self, *args, **kwargs):
            yield item

    return wrapper


class _FaultInjectable:
    """Міксин: автоматично обгортає всі публічні async-методи підкласу перевіркою збою."""

    component = "unknown"

    def _init_faults(self) -> None:
        self.down = False
        self.fail_next = 0
        self.delay = 0.0
        self.calls = 0

    async def _fault(self) -> None:
        if not hasattr(self, "down"):
            self._init_faults()
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.down:
            raise StubUnavailableError(self.component)
        if self.fail_next > 0:
            self.fail_next -= 1
            raise StubUnavailableError(self.component)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name, fn in list(vars(cls).items()):
            if name.startswith("_") or name in _NO_FAULT:
                continue
            if inspect.isasyncgenfunction(fn):
                setattr(cls, name, _wrap_asyncgen(fn))
            elif inspect.iscoroutinefunction(fn):
                setattr(cls, name, _wrap_async(fn))


# ---------------------------------------------------------------------------
# MongoDB Stub
# ---------------------------------------------------------------------------


class MongoServiceStub(_FaultInjectable, MongoServiceBase):
    component = "mongo"

    def __init__(self) -> None:
        self._init_faults()
        self._episodes: dict[str, dict] = {}
        self._shows: dict[str, dict] = {}

    async def startup(self) -> None:
        log.warning("STUB: MongoServiceStub started (in-memory)")

    async def shutdown(self) -> None:
        pass

    async def create_episode(self, episode: EpisodeCreate) -> Episode:
        data = episode.model_dump()
        self._episodes[data["episode_id"]] = data
        show_id = data["show_id"]
        if show_id not in self._shows:
            self._shows[show_id] = {
                "show_id": show_id,
                "show_title": data["show_title"],
                "topics": data["topics"],
                "host_ids": data["host_ids"],
            }
        return Episode(**data)

    async def get_episode(self, episode_id: str) -> EpisodeCard | None:
        data = self._episodes.get(episode_id)
        return EpisodeCard(**data) if data else None

    async def update_episode(
        self, episode_id: str, updates: dict[str, Any]
    ) -> Episode | None:
        if episode_id not in self._episodes:
            return None
        self._episodes[episode_id].update(updates)
        return Episode(**self._episodes[episode_id])

    async def delete_episode(self, episode_id: str) -> bool:
        return self._episodes.pop(episode_id, None) is not None

    async def list_episodes(
        self,
        topic: str | None = None,
        year: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[EpisodeListItem]:
        items = list(self._episodes.values())
        if topic:
            items = [e for e in items if topic in e.get("topics", [])]
        if year:
            items = [e for e in items if e.get("year") == year]
        if min_duration:
            items = [e for e in items if e.get("duration_sec", 0) >= min_duration]
        if max_duration:
            items = [e for e in items if e.get("duration_sec", 0) <= max_duration]

        total = len(items)
        start = (page - 1) * page_size
        page_items = items[start : start + page_size]
        return PaginatedResponse(
            items=[EpisodeListItem(**e) for e in page_items],
            total=total,
            page=page,
            page_size=page_size,
            pages=max(1, math.ceil(total / page_size)),
        )

    async def get_show(self, show_id: str) -> ShowDetail | None:
        show = self._shows.get(show_id)
        if not show:
            return None
        episodes = [
            e for e in self._episodes.values() if e.get("show_id") == show_id
        ]
        return ShowDetail(
            **show,
            host_names=[],
            episode_count=len(episodes),
            recent_episodes=[
                {
                    "episode_id": e["episode_id"],
                    "title": e["title"],
                    "published": e["published"],
                    "duration_sec": e["duration_sec"],
                }
                for e in sorted(episodes, key=lambda x: x["published"], reverse=True)[
                    :10
                ]
            ],
        )

    async def bulk_insert_episodes(self, episodes: list[dict[str, Any]]) -> int:
        count = 0
        for ep in episodes:
            if ep["episode_id"] in self._episodes:
                continue  # як unique-індекс у MongoDB: дублікати ігноруються
            self._episodes[ep["episode_id"]] = ep
            show_id = ep["show_id"]
            if show_id not in self._shows:
                self._shows[show_id] = {
                    "show_id": show_id,
                    "show_title": ep.get("show_title", ""),
                    "topics": ep.get("topics", []),
                    "host_ids": ep.get("host_ids", []),
                }
            count += 1
        return count

    async def count_by_topic(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for ep in self._episodes.values():
            for t in ep.get("topics", []):
                counts[t] = counts.get(t, 0) + 1
        return counts

    async def avg_duration_by_topic(self) -> dict[str, float]:
        sums: dict[str, list[int]] = {}
        for ep in self._episodes.values():
            for t in ep.get("topics", []):
                sums.setdefault(t, []).append(ep.get("duration_sec", 0))
        return {t: sum(v) / len(v) for t, v in sums.items() if v}

    async def total_count(self) -> int:
        return len(self._episodes)

    async def drop_all(self) -> None:
        self._episodes.clear()
        self._shows.clear()

    async def get_many(self, episode_ids: list[str]) -> list[dict[str, Any]]:
        return [dict(self._episodes[i]) for i in episode_ids if i in self._episodes]

    async def iter_all(self, batch_size: int = 500) -> AsyncIterator[list[dict[str, Any]]]:
        docs = list(self._episodes.values())
        for i in range(0, len(docs), batch_size):
            yield [dict(d) for d in docs[i : i + batch_size]]

    async def fallback_search(self, request: SearchRequest) -> SearchResponse:
        words = [w for w in tokenize(request.query) if len(w) > 1] or [request.query.strip().lower()]
        rx = re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE)
        hits = [
            SearchHit(
                episode_id=d["episode_id"],
                show_title=d.get("show_title", ""),
                title=d.get("title", ""),
                topics=d.get("topics", []),
                published=d.get("published", ""),
                duration_sec=d.get("duration_sec", 0),
            )
            for d in self._episodes.values()
            if rx.search(d.get("title", "")) or rx.search(d.get("description", ""))
        ]
        start = (request.page - 1) * request.page_size
        return SearchResponse(
            hits=hits[start : start + request.page_size],
            total=len(hits),
            page=request.page,
            page_size=request.page_size,
            source="mongo-fallback",
            degraded=True,
        )

    async def ping(self) -> float:
        return 0.01


# ---------------------------------------------------------------------------
# Elasticsearch Stub
# ---------------------------------------------------------------------------


class ElasticServiceStub(_FaultInjectable, ElasticServiceBase):
    component = "elastic"

    def __init__(self) -> None:
        self._init_faults()
        self._docs: dict[str, dict] = {}

    async def startup(self) -> None:
        log.warning("STUB: ElasticServiceStub started (in-memory)")

    async def shutdown(self) -> None:
        pass

    async def index_episode(self, episode: dict[str, Any]) -> None:
        self._docs[episode["episode_id"]] = episode

    async def bulk_index_episodes(self, episodes: list[dict[str, Any]]) -> int:
        for ep in episodes:
            self._docs[ep["episode_id"]] = ep
        return len(episodes)

    async def search(self, request: SearchRequest) -> SearchResponse:
        words = tokenize(request.query) or [request.query.lower()]
        hits = []
        for doc in self._docs.values():
            if request.topic and request.topic not in doc.get("topics", []):
                continue
            if request.year and doc.get("year") != request.year:
                continue
            dur = doc.get("duration_sec", 0) or 0
            if request.min_duration is not None and dur < request.min_duration:
                continue
            if request.max_duration is not None and dur > request.max_duration:
                continue
            searchable = f"{doc.get('title', '')} {doc.get('description', '')}".lower()
            if all(w in searchable for w in words):
                hits.append(
                    SearchHit(
                        episode_id=doc["episode_id"],
                        show_title=doc.get("show_title", ""),
                        title=doc.get("title", ""),
                        topics=doc.get("topics", []),
                        published=doc.get("published", ""),
                        duration_sec=doc.get("duration_sec", 0),
                        score=1.0,
                        highlights={"title": [doc.get("title", "")]},
                    )
                )
        if request.sort in ("newest", "oldest"):
            hits.sort(key=lambda h: h.published or "", reverse=request.sort == "newest")
        elif request.sort in ("longest", "shortest"):
            hits.sort(key=lambda h: h.duration_sec, reverse=request.sort == "longest")
        start = (request.page - 1) * request.page_size
        return SearchResponse(
            hits=hits[start : start + request.page_size],
            total=len(hits),
            page=request.page,
            page_size=request.page_size,
            source="elastic",
        )

    async def suggest(
        self, prefix: str, field: str = "title"
    ) -> list[Suggestion]:
        prefix_lower = prefix.lower()
        results = []
        seen = set()
        for doc in self._docs.values():
            val = doc.get(field, "")
            if val.lower().startswith(prefix_lower) and val not in seen:
                results.append(Suggestion(text=val, score=1.0))
                seen.add(val)
            if len(results) >= 5:
                break
        return results

    async def total_indexed(self) -> int:
        return len(self._docs)

    async def drop_all(self) -> None:
        self._docs.clear()

    async def delete_episode(self, episode_id: str) -> bool:
        return self._docs.pop(episode_id, None) is not None

    async def refresh(self) -> None:
        pass

    async def ping(self) -> float:
        return 0.01

    async def cluster_status(self) -> str:
        return "green"


# ---------------------------------------------------------------------------
# Neo4j Stub
# ---------------------------------------------------------------------------


class Neo4jServiceStub(_FaultInjectable, Neo4jServiceBase):
    component = "neo4j"

    def __init__(self) -> None:
        self._init_faults()
        self._persons: dict[str, dict] = {}
        self._episodes: dict[str, dict] = {}
        self._shows: dict[str, dict] = {}

    async def startup(self) -> None:
        log.warning("STUB: Neo4jServiceStub started (in-memory)")

    async def shutdown(self) -> None:
        pass

    async def upsert_episode_graph(self, episode: dict[str, Any]) -> None:
        eid = episode["episode_id"]
        self._episodes[eid] = episode
        sid = episode["show_id"]
        if sid not in self._shows:
            self._shows[sid] = {
                "show_id": sid,
                "show_title": episode.get("show_title", ""),
                "topics": episode.get("topics", []),
            }
        for pid in episode.get("host_ids", []):
            self._persons.setdefault(pid, {"person_id": pid, "name": ""})
        for i, pid in enumerate(episode.get("guest_ids", [])):
            names = episode.get("guest_names", [])
            name = names[i] if i < len(names) else ""
            self._persons.setdefault(pid, {"person_id": pid, "name": name})

    async def bulk_upsert_graph(self, episodes: list[dict[str, Any]]) -> int:
        for ep in episodes:
            await self.upsert_episode_graph(ep)
        return len(episodes)

    async def get_person_detail(
        self, person_id: str, offset: int = 0, limit: int = 100
    ) -> PersonDetail | None:
        person = self._persons.get(person_id)
        if not person:
            return None
        hosted = [
            {"show_id": s["show_id"], "show_title": s["show_title"]}
            for s in self._shows.values()
            for ep in self._episodes.values()
            if ep.get("show_id") == s["show_id"]
            and person_id in ep.get("host_ids", [])
        ]
        appearances = [
            {
                "episode_id": ep["episode_id"],
                "title": ep.get("title", ""),
                "show_title": ep.get("show_title", ""),
                "published": ep.get("published", ""),
            }
            for ep in self._episodes.values()
            if person_id in ep.get("guest_ids", [])
        ]
        appearances.reverse()  # як у Neo4j: нещодавно додані першими (порядок ланцюжка зв'язків)
        by_show: dict[str, dict[str, Any]] = {}
        for ep in self._episodes.values():
            if person_id in ep.get("guest_ids", []):
                row = by_show.setdefault(ep.get("show_id", ""), {
                    "show_id": ep.get("show_id", ""), "show_title": ep.get("show_title", ""), "count": 0})
                row["count"] += 1
        offset, limit = max(0, int(offset)), max(1, int(limit))
        return PersonDetail(
            person_id=person_id,
            name=person.get("name", ""),
            hosted_shows=hosted,
            guest_appearances=appearances[offset:offset + limit],
            total_appearances=len(appearances),
            appearances_by_show=sorted(by_show.values(), key=lambda r: (-r["count"], r["show_id"])),
            appearances_offset=offset,
            appearances_limit=limit,
        )

    async def get_guest_appearances(
        self, person_id: str
    ) -> list[dict[str, Any]]:
        return [
            {
                "episode_id": ep["episode_id"],
                "title": ep.get("title", ""),
                "show_id": ep.get("show_id", ""),
                "show_title": ep.get("show_title", ""),
                "published": ep.get("published", ""),
            }
            for ep in self._episodes.values()
            if person_id in ep.get("guest_ids", [])
        ]

    async def recommend_by_topic(
        self, show_id: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        show = self._shows.get(show_id)
        if not show:
            return []
        topics = set(show.get("topics", []))
        return [
            {"show_id": s["show_id"], "show_title": s["show_title"], "topics": s["topics"]}
            for s in self._shows.values()
            if s["show_id"] != show_id and set(s.get("topics", [])) & topics
        ][:limit]

    async def recommend_by_guest(
        self, episode_id: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        ep = self._episodes.get(episode_id)
        if not ep:
            return []
        guest_ids = set(ep.get("guest_ids", []))
        results = []
        for other in self._episodes.values():
            if other["episode_id"] == episode_id:
                continue
            if set(other.get("guest_ids", [])) & guest_ids:
                results.append(
                    {
                        "episode_id": other["episode_id"],
                        "title": other.get("title", ""),
                        "show_title": other.get("show_title", ""),
                    }
                )
            if len(results) >= limit:
                break
        return results

    async def collaboration_graph(
        self, person_id: str, depth: int = 2
    ) -> dict[str, Any]:
        return {"center": person_id, "nodes": [], "edges": []}

    async def search_persons(
        self, name: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        name_lower = name.lower()
        results = []
        for p in self._persons.values():
            if name_lower in p.get("name", "").lower():
                ep_count = sum(
                    1 for ep in self._episodes.values()
                    if p["person_id"] in ep.get("guest_ids", [])
                )
                results.append({
                    "person_id": p["person_id"],
                    "name": p.get("name", ""),
                    "episodes": ep_count,
                    "shows": 0,
                })
        results.sort(key=lambda x: x["episodes"], reverse=True)
        return results[:limit]

    async def common_guests(
        self, show_id_1: str, show_id_2: str
    ) -> list[dict[str, Any]]:
        if show_id_1 == show_id_2:
            return []
        eps1 = [e for e in self._episodes.values() if e.get("show_id") == show_id_1]
        eps2 = [e for e in self._episodes.values() if e.get("show_id") == show_id_2]

        def titles(eps: list[dict[str, Any]], gid: str) -> list[str]:
            return [e.get("title", "") for e in eps if gid in e.get("guest_ids", [])]

        guests1 = {gid for e in eps1 for gid in e.get("guest_ids", [])}
        guests2 = {gid for e in eps2 for gid in e.get("guest_ids", [])}
        rows = []
        for gid in guests1 & guests2:
            t1, t2 = titles(eps1, gid), titles(eps2, gid)
            rows.append({"person_id": gid, "name": self._persons.get(gid, {}).get("name", ""),
                         "show1_episodes": t1[:5], "show2_episodes": t2[:5],
                         "total_appearances": len(t1) + len(t2)})
        rows.sort(key=lambda r: -r["total_appearances"])
        return rows

    async def shortest_path(
        self, person_id_1: str, person_id_2: str
    ) -> dict[str, Any]:
        return {"path_nodes": [], "path_length": -1}

    async def top_guests(self, limit: int = 20) -> list[dict[str, Any]]:
        counts: dict[str, set] = {}
        ep_counts: dict[str, int] = {}
        for ep in self._episodes.values():
            show_id = ep.get("show_id", "")
            for gid in ep.get("guest_ids", []):
                counts.setdefault(gid, set()).add(show_id)
                ep_counts[gid] = ep_counts.get(gid, 0) + 1
        results = [
            {"person_id": gid, "name": self._persons.get(gid, {}).get("name", ""),
             "shows_count": len(shows), "episodes_count": ep_counts.get(gid, 0),
             "show_names": []}
            for gid, shows in counts.items() if len(shows) > 1
        ]
        results.sort(key=lambda x: (x["shows_count"], x["episodes_count"]), reverse=True)
        return results[:limit]

    async def list_shows(
        self, topic: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        results = []
        for s in self._shows.values():
            if topic and topic not in s.get("topics", []):
                continue
            ep_count = sum(1 for e in self._episodes.values() if e.get("show_id") == s["show_id"])
            results.append({
                "show_id": s["show_id"],
                "show_title": s.get("show_title", ""),
                "topics": s.get("topics", []),
                "episode_count": ep_count,
                "guest_count": 0,
            })
        results.sort(key=lambda x: x["episode_count"], reverse=True)
        return results[:limit]

    async def total_nodes(self) -> dict[str, int]:
        return {
            "persons": len(self._persons),
            "episodes": len(self._episodes),
            "shows": len(self._shows),
        }

    async def drop_all(self) -> None:
        self._persons.clear()
        self._episodes.clear()
        self._shows.clear()

    async def delete_episode(self, episode_id: str) -> bool:
        return self._episodes.pop(episode_id, None) is not None

    async def ping(self) -> float:
        return 0.01


# ---------------------------------------------------------------------------
# Redis Stub
# ---------------------------------------------------------------------------


class RedisServiceStub(_FaultInjectable, RedisServiceBase):
    """In-memory Redis з тією ж семантикою ключів, що й RedisService."""

    component = "redis"

    def __init__(self) -> None:
        self._init_faults()
        self._kv: dict[str, tuple[str, float | None]] = {}  # key -> (json, expires_at)
        self._stats: dict[str, int] = {"total_queries": 0, "cache_hits": 0, "cache_misses": 0}
        self._generator_speed: int | None = None
        self._epoch: int = 0
        self._recent: dict[str, deque[dict[str, Any]]] = {}
        self._outbox: dict[str, deque[str]] = {}

    async def startup(self) -> None:
        log.warning("STUB: RedisServiceStub started (in-memory)")

    async def shutdown(self) -> None:
        pass

    # --- KV з TTL ---

    def _get(self, key: str) -> str | None:
        item = self._kv.get(key)
        if item is None:
            return None
        raw, exp = item
        if exp is not None and time.monotonic() > exp:
            self._kv.pop(key, None)
            return None
        return raw

    def _set(self, key: str, raw: str, ttl: int | None = None) -> None:
        self._kv[key] = (raw, time.monotonic() + ttl if ttl else None)

    async def get_json(self, key: str) -> Any | None:
        raw = self._get(key)
        return json.loads(raw) if raw is not None else None

    async def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        self._set(key, json.dumps(value, ensure_ascii=False), ttl)

    async def delete_keys(self, *keys: str) -> int:
        return sum(1 for k in keys if self._kv.pop(k, None) is not None)

    # --- Legacy-кеш ---

    async def get_cached(self, query: str) -> Any | None:
        return await self.get_json(f"cache:{self.normalize_query(query)}")

    async def set_cached(self, query: str, result: Any, ttl: int = 300) -> None:
        await self.set_json(f"cache:{self.normalize_query(query)}", result, ttl)

    async def invalidate(self, pattern: str) -> int:
        keys = [
            k for k in self._kv
            if (k.startswith("search:") or (k.startswith("cache:") and k != "cache:epoch")) and pattern in k
        ]
        for k in keys:
            del self._kv[k]
        return len(keys)

    async def cache_keys_count(self) -> int:
        return sum(1 for k in list(self._kv) if k.startswith("search:") and self._get(k) is not None)

    # --- Статистика ---

    async def incr_stat(self, key: str, amount: int = 1) -> int:
        self._stats[key] = self._stats.get(key, 0) + amount
        return self._stats[key]

    async def incr_stats(self, amounts: dict[str, int]) -> None:
        for key, amount in amounts.items():
            self._stats[key] = self._stats.get(key, 0) + amount

    async def get_stats(self) -> CacheStats:
        total = self._stats.get("total_queries", 0)
        hits = self._stats.get("cache_hits", 0)
        return CacheStats(
            total_queries=total,
            cache_hits=hits,
            cache_misses=self._stats.get("cache_misses", 0),
            hit_rate=hits / total if total > 0 else 0.0,
        )

    async def reset_stats(self) -> None:
        self._stats = {"total_queries": 0, "cache_hits": 0, "cache_misses": 0}

    # --- Генератор ---

    async def set_generator_speed(self, records_per_sec: int) -> None:
        self._generator_speed = int(records_per_sec)

    async def get_generator_speed(self) -> int:
        if self._generator_speed is None:
            from app.config import settings

            return settings.default_generator_speed
        return self._generator_speed

    def normalize_query(self, query: str) -> str:
        return _normalize(query)

    async def ping(self) -> float:
        return 0.01

    # --- Епоха ---

    async def get_epoch(self) -> int:
        return self._epoch

    async def bump_epoch(self) -> int:
        self._epoch += 1
        return self._epoch

    # --- Історія запитів ---

    async def push_recent_query(self, item: dict[str, Any], limit: int = 50) -> None:
        origin = item.get("origin", "user") or "user"
        q = self._recent.setdefault(origin, deque())
        q.appendleft(dict(item))
        while len(q) > max(limit, 200):
            q.pop()

    async def get_recent_queries(self, limit: int = 50, origin: str = "user") -> list[dict[str, Any]]:
        if origin == "all":
            items = [x for q in self._recent.values() for x in q]
            items.sort(key=lambda x: x.get("ts", 0), reverse=True)
        else:
            items = list(self._recent.get(origin, ()))
        return items[:limit]

    # --- Outbox ---

    async def queue_push(self, key: str, items: list[str]) -> int:
        q = self._outbox.setdefault(key, deque())
        q.extend(items)
        return len(q)

    async def queue_peek(self, key: str, n: int) -> list[str]:
        return list(self._outbox.get(key, ()))[:n]

    async def queue_drop_head(self, key: str, n: int) -> None:
        q = self._outbox.setdefault(key, deque())
        for _ in range(min(n, len(q))):
            q.popleft()

    async def queue_size(self, key: str) -> int:
        return len(self._outbox.get(key, ()))

    async def outbox_push(self, db: str, episode_ids: list[str]) -> int:
        q = self._outbox.setdefault(db, deque())
        q.extend(episode_ids)
        return len(q)

    async def outbox_pop(self, db: str, count: int) -> list[str]:
        q = self._outbox.setdefault(db, deque())
        return [q.popleft() for _ in range(min(count, len(q)))]

    async def outbox_size(self, db: str) -> int:
        return len(self._outbox.get(db, ()))
