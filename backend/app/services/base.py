"""Абстрактні інтерфейси сервісів.

Роутери залежать ТІЛЬКИ від цих ABC — ніколи від конкретних реалізацій.
Кожен учасник команди реалізує свій сервіс у відповідному файлі.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.models.common import PaginatedResponse
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.person import PersonDetail
from app.models.search import SearchRequest, SearchResponse, Suggestion
from app.models.show import ShowDetail
from app.models.stats import CacheStats


# ---------------------------------------------------------------------------
# MongoDB — Женя (mongodb_service.py)
# ---------------------------------------------------------------------------


class MongoServiceBase(ABC):
    """Інтерфейс основного сховища документів (MongoDB)."""

    @abstractmethod
    async def startup(self) -> None: ...

    @abstractmethod
    async def shutdown(self) -> None: ...

    # --- CRUD ---

    @abstractmethod
    async def create_episode(self, episode: EpisodeCreate) -> Episode: ...

    @abstractmethod
    async def get_episode(self, episode_id: str) -> EpisodeCard | None: ...

    @abstractmethod
    async def update_episode(
        self, episode_id: str, updates: dict[str, Any]
    ) -> Episode | None: ...

    @abstractmethod
    async def delete_episode(self, episode_id: str) -> bool: ...

    # --- Фільтрація та пагінація ---

    @abstractmethod
    async def list_episodes(
        self,
        topic: str | None = None,
        year: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[EpisodeListItem]: ...

    # --- Show ---

    @abstractmethod
    async def get_show(self, show_id: str) -> ShowDetail | None: ...

    # --- Bulk ---

    @abstractmethod
    async def bulk_insert_episodes(self, episodes: list[dict[str, Any]]) -> int: ...

    # --- Агрегації ---

    @abstractmethod
    async def count_by_topic(self) -> dict[str, int]: ...

    @abstractmethod
    async def avg_duration_by_topic(self) -> dict[str, float]: ...

    @abstractmethod
    async def total_count(self) -> int: ...

    @abstractmethod
    async def drop_all(self) -> None: ...


# ---------------------------------------------------------------------------
# Elasticsearch — Назар (elasticsearch_service.py)
# ---------------------------------------------------------------------------


class ElasticServiceBase(ABC):
    """Інтерфейс повнотекстового пошуку (Elasticsearch)."""

    @abstractmethod
    async def startup(self) -> None: ...

    @abstractmethod
    async def shutdown(self) -> None: ...

    @abstractmethod
    async def index_episode(self, episode: dict[str, Any]) -> None: ...

    @abstractmethod
    async def bulk_index_episodes(self, episodes: list[dict[str, Any]]) -> int: ...

    @abstractmethod
    async def search(self, request: SearchRequest) -> SearchResponse: ...

    @abstractmethod
    async def suggest(
        self, prefix: str, field: str = "title"
    ) -> list[Suggestion]: ...

    @abstractmethod
    async def total_indexed(self) -> int: ...

    @abstractmethod
    async def drop_all(self) -> None: ...


# ---------------------------------------------------------------------------
# Neo4j — Міша (neo4j_service.py)
# ---------------------------------------------------------------------------


class Neo4jServiceBase(ABC):
    """Інтерфейс графової БД (Neo4j)."""

    @abstractmethod
    async def startup(self) -> None: ...

    @abstractmethod
    async def shutdown(self) -> None: ...

    @abstractmethod
    async def upsert_episode_graph(self, episode: dict[str, Any]) -> None: ...

    @abstractmethod
    async def bulk_upsert_graph(self, episodes: list[dict[str, Any]]) -> int: ...

    @abstractmethod
    async def get_person_detail(self, person_id: str) -> PersonDetail | None: ...

    @abstractmethod
    async def get_guest_appearances(
        self, person_id: str
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def recommend_by_topic(
        self, show_id: str, limit: int = 5
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def recommend_by_guest(
        self, episode_id: str, limit: int = 5
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def collaboration_graph(
        self, person_id: str, depth: int = 2
    ) -> dict[str, Any]: ...

    @abstractmethod
    async def search_persons(
        self, name: str, limit: int = 20
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def common_guests(
        self, show_id_1: str, show_id_2: str
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def shortest_path(
        self, person_id_1: str, person_id_2: str
    ) -> dict[str, Any]: ...

    @abstractmethod
    async def top_guests(
        self, limit: int = 20
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def list_shows(
        self, topic: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def total_nodes(self) -> dict[str, int]: ...

    @abstractmethod
    async def drop_all(self) -> None: ...


# ---------------------------------------------------------------------------
# Redis — Женя (redis_service.py)
# ---------------------------------------------------------------------------


class RedisServiceBase(ABC):
    """Інтерфейс кешування та стану (Redis)."""

    @abstractmethod
    async def startup(self) -> None: ...

    @abstractmethod
    async def shutdown(self) -> None: ...

    # --- Кеш пошуку ---

    @abstractmethod
    async def get_cached(self, query: str) -> Any | None: ...

    @abstractmethod
    async def set_cached(
        self, query: str, result: Any, ttl: int = 300
    ) -> None: ...

    @abstractmethod
    async def invalidate(self, pattern: str) -> int: ...

    # --- Лічильники статистики ---

    @abstractmethod
    async def incr_stat(self, key: str, amount: int = 1) -> int: ...

    @abstractmethod
    async def get_stats(self) -> CacheStats: ...

    # --- Конфігурація генератора ---

    @abstractmethod
    async def set_generator_speed(self, records_per_sec: int) -> None: ...

    @abstractmethod
    async def get_generator_speed(self) -> int: ...

    @abstractmethod
    async def reset_stats(self) -> None: ...

    # --- Нормалізація запитів ---

    @abstractmethod
    def normalize_query(self, query: str) -> str: ...
