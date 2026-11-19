"""In-memory стаби всіх сервісів.

Дозволяють запустити бекенд без Docker та реальних БД.
USE_STUBS=true в .env активує ці реалізації.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from app.models.common import PaginatedResponse
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.person import PersonDetail
from app.models.search import SearchHit, SearchRequest, SearchResponse, Suggestion
from app.models.show import ShowDetail
from app.models.stats import CacheStats

from .base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# MongoDB Stub
# ---------------------------------------------------------------------------


class MongoServiceStub(MongoServiceBase):

    def __init__(self) -> None:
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


# ---------------------------------------------------------------------------
# Elasticsearch Stub
# ---------------------------------------------------------------------------


class ElasticServiceStub(ElasticServiceBase):

    def __init__(self) -> None:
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
        query_lower = request.query.lower()
        hits = []
        for doc in self._docs.values():
            searchable = f"{doc.get('title', '')} {doc.get('description', '')}".lower()
            if query_lower in searchable:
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
        start = (request.page - 1) * request.page_size
        return SearchResponse(
            hits=hits[start : start + request.page_size],
            total=len(hits),
            page=request.page,
            page_size=request.page_size,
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


# ---------------------------------------------------------------------------
# Neo4j Stub
# ---------------------------------------------------------------------------


class Neo4jServiceStub(Neo4jServiceBase):

    def __init__(self) -> None:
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

    async def get_person_detail(self, person_id: str) -> PersonDetail | None:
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
        return PersonDetail(
            person_id=person_id,
            name=person.get("name", ""),
            hosted_shows=hosted,
            guest_appearances=appearances,
            total_appearances=len(appearances),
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
        eps1 = [e for e in self._episodes.values() if e.get("show_id") == show_id_1]
        eps2 = [e for e in self._episodes.values() if e.get("show_id") == show_id_2]
        guests1 = {gid for e in eps1 for gid in e.get("guest_ids", [])}
        guests2 = {gid for e in eps2 for gid in e.get("guest_ids", [])}
        common = guests1 & guests2
        return [
            {"person_id": gid, "name": self._persons.get(gid, {}).get("name", ""),
             "show1_episodes": [], "show2_episodes": [], "total_appearances": 0}
            for gid in common
        ]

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


# ---------------------------------------------------------------------------
# Redis Stub
# ---------------------------------------------------------------------------


class RedisServiceStub(RedisServiceBase):

    def __init__(self) -> None:
        self._cache: dict[str, Any] = {}
        self._stats: dict[str, int] = {
            "total_queries": 0,
            "cache_hits": 0,
            "cache_misses": 0,
        }
        self._generator_speed: int = 100
        self._generator_running: bool = False

    async def startup(self) -> None:
        log.warning("STUB: RedisServiceStub started (in-memory)")

    async def shutdown(self) -> None:
        pass

    async def get_cached(self, query: str) -> Any | None:
        key = self.normalize_query(query)
        result = self._cache.get(key)
        if result is not None:
            self._stats["cache_hits"] += 1
        else:
            self._stats["cache_misses"] += 1
        self._stats["total_queries"] += 1
        return result

    async def set_cached(
        self, query: str, result: Any, ttl: int = 300
    ) -> None:
        key = self.normalize_query(query)
        self._cache[key] = result

    async def invalidate(self, pattern: str) -> int:
        keys = [k for k in self._cache if pattern in k]
        for k in keys:
            del self._cache[k]
        return len(keys)

    async def incr_stat(self, key: str, amount: int = 1) -> int:
        self._stats[key] = self._stats.get(key, 0) + amount
        return self._stats[key]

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
        self._cache.clear()

    async def set_generator_speed(self, records_per_sec: int) -> None:
        self._generator_speed = records_per_sec

    async def get_generator_speed(self) -> int:
        return self._generator_speed

    def normalize_query(self, query: str) -> str:
        words = query.lower().split()
        return " ".join(sorted(words))
