"""MongoDB сервіс — реалізує Женя.

Використовує motor (async MongoDB driver).
Підключення до sharded кластеру через mongos.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import BulkWriteError

from app.config import settings
from app.models.common import PaginatedResponse
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.show import ShowDetail
from app.services.base import MongoServiceBase

log = logging.getLogger(__name__)


class MongoService(MongoServiceBase):
    """Реалізація основного сховища документів (MongoDB) через motor."""

    def __init__(self) -> None:
        self._client: AsyncIOMotorClient | None = None
        self._db = None
        self._collection = None

    # --- Lifecycle ---

    async def startup(self) -> None:
        self._client = AsyncIOMotorClient(settings.mongo_uri)
        self._db = self._client[settings.mongo_db]
        self._collection = self._db.episodes

        # Створюємо індекси
        await self._collection.create_index("episode_id", unique=True)
        await self._collection.create_index("show_id")
        await self._collection.create_index("topics")
        await self._collection.create_index("year")
        await self._collection.create_index("duration_sec")
        await self._collection.create_index("published")

        log.info("MongoService started, connected to %s", settings.mongo_uri)

    async def shutdown(self) -> None:
        if self._client:
            self._client.close()
            log.info("MongoService shutdown")

    # --- CRUD ---

    async def create_episode(self, episode: EpisodeCreate) -> Episode:
        data = episode.model_dump()
        await self._collection.insert_one(data)
        return Episode(**data)

    async def get_episode(self, episode_id: str) -> EpisodeCard | None:
        doc = await self._collection.find_one(
            {"episode_id": episode_id}, {"_id": 0}
        )
        if doc is None:
            return None
        return EpisodeCard(**doc)

    async def update_episode(
        self, episode_id: str, updates: dict[str, Any]
    ) -> Episode | None:
        result = await self._collection.find_one_and_update(
            {"episode_id": episode_id},
            {"$set": updates},
            return_document=True,
            projection={"_id": 0},
        )
        if result is None:
            return None
        return Episode(**result)

    async def delete_episode(self, episode_id: str) -> bool:
        result = await self._collection.delete_one({"episode_id": episode_id})
        return result.deleted_count > 0

    # --- Фільтрація та пагінація ---

    async def list_episodes(
        self,
        topic: str | None = None,
        year: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[EpisodeListItem]:
        q: dict[str, Any] = {}
        if topic:
            q["topics"] = topic
        if year:
            q["year"] = year
        if min_duration or max_duration:
            q["duration_sec"] = {}
            if min_duration:
                q["duration_sec"]["$gte"] = min_duration
            if max_duration:
                q["duration_sec"]["$lte"] = max_duration

        total = await self._collection.count_documents(q)
        skip = (page - 1) * page_size

        cursor = (
            self._collection.find(q, {"_id": 0})
            .sort("published", -1)
            .skip(skip)
            .limit(page_size)
        )
        docs = await cursor.to_list(length=page_size)

        return PaginatedResponse(
            items=[EpisodeListItem(**doc) for doc in docs],
            total=total,
            page=page,
            page_size=page_size,
            pages=max(1, math.ceil(total / page_size)),
        )

    # --- Show ---

    async def get_show(self, show_id: str) -> ShowDetail | None:
        # Знаходимо всі епізоди даного шоу
        cursor = self._collection.find(
            {"show_id": show_id}, {"_id": 0}
        ).sort("published", -1)
        episodes = await cursor.to_list(length=1000)

        if not episodes:
            return None

        first = episodes[0]
        recent = [
            {
                "episode_id": e["episode_id"],
                "title": e["title"],
                "published": e["published"],
                "duration_sec": e["duration_sec"],
            }
            for e in episodes[:10]
        ]

        return ShowDetail(
            show_id=show_id,
            show_title=first.get("show_title", ""),
            topics=first.get("topics", []),
            host_ids=first.get("host_ids", []),
            host_names=first.get("host_names", []),
            episode_count=len(episodes),
            recent_episodes=recent,
        )

    # --- Bulk ---

    async def bulk_insert_episodes(self, episodes: list[dict[str, Any]]) -> int:
        if not episodes:
            return 0
        try:
            result = await self._collection.insert_many(episodes, ordered=False)
            return len(result.inserted_ids)
        except BulkWriteError as e:
            # Дублікати ігноруються, рахуємо тільки вставлені
            return e.details.get("nInserted", 0)

    # --- Агрегації ---

    async def count_by_topic(self) -> dict[str, int]:
        pipeline = [
            {"$unwind": "$topics"},
            {"$group": {"_id": "$topics", "count": {"$sum": 1}}},
        ]
        result: dict[str, int] = {}
        async for doc in self._collection.aggregate(pipeline):
            result[doc["_id"]] = doc["count"]
        return result

    async def avg_duration_by_topic(self) -> dict[str, float]:
        pipeline = [
            {"$unwind": "$topics"},
            {"$group": {"_id": "$topics", "avg": {"$avg": "$duration_sec"}}},
        ]
        result: dict[str, float] = {}
        async for doc in self._collection.aggregate(pipeline):
            result[doc["_id"]] = doc["avg"]
        return result

    async def total_count(self) -> int:
        return await self._collection.count_documents({})

    async def drop_all(self) -> None:
        await self._collection.delete_many({})
        log.info("MongoDB: all episodes deleted")
