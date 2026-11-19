from __future__ import annotations

from pydantic import BaseModel


class SearchRequest(BaseModel):
    query: str
    topic: str | None = None
    year: int | None = None
    min_duration: int | None = None
    max_duration: int | None = None
    page: int = 1
    page_size: int = 20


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


class Suggestion(BaseModel):
    text: str
    score: float = 0.0
