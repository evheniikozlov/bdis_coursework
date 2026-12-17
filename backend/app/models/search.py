from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SearchRequest(BaseModel):
    query: str = Field(..., max_length=500)
    topic: str | None = None
    year: int | None = None
    min_duration: int | None = Field(None, ge=0)
    max_duration: int | None = Field(None, ge=0)
    page: int = Field(1, ge=1, le=500)
    page_size: int = Field(20, ge=1, le=100)
    # relevance — за _score; newest/oldest — за датою; longest/shortest — за тривалістю
    sort: Literal["relevance", "newest", "oldest", "longest", "shortest"] = "relevance"


class SearchHit(BaseModel):
    episode_id: str
    show_title: str
    title: str
    topics: list[str] = []
    published: str = ""
    duration_sec: int = 0
    score: float = 0.0
    highlights: dict[str, list[str]] = {}  # {field: [highlighted_fragments]}


class SearchResponse(BaseModel):
    hits: list[SearchHit]
    total: int
    page: int
    page_size: int
    facets: dict[str, dict[str, int]] = {}  # {field: {value: count}}
    # --- Діагностика кешу / джерела (заповнює шар застосунку) ---
    source: str = "elastic"  # "redis" | "elastic" | "mongo-fallback"
    took_ms: float = 0.0  # повний час обробки запиту на бекенді
    normalized_query: str = ""  # нормалізований ключ кешу (без фільтрів)
    cache_key: str = ""  # повний ключ у Redis
    cache_epoch: int = 0  # епоха кешу на момент відповіді
    degraded: bool = False  # True якщо відповідь з fallback (ES або Redis недоступні)
    total_capped: bool = False  # total — нижня межа (деградований пошук не рахує всі збіги): UI показує «N+»


class RecentQuery(BaseModel):
    """Запис в історії пошукових запитів (Redis list recent:queries)."""

    query: str
    normalized: str = ""
    filters: dict = {}
    total: int = 0
    status: str = "Пусто"  # "Знайдено" | "Пусто" | "Помилка"
    source: str = "elastic"
    took_ms: float = 0.0
    ts: float = 0.0  # unix time
    origin: str = "user"  # "user" | "shadow"


class Suggestion(BaseModel):
    text: str
    score: float = 0.0
