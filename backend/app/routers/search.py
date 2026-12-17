"""Пошук: повнотекстовий (ES + кеш Redis), автодоповнення, історія запитів.

Тонкий контролер — уся логіка (кеш, fallback, історія) у app.application.queries.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query

from app.application.queries import Queries
from app.dependencies import get_queries
from app.models.search import SearchRequest, SearchResponse, Suggestion

router = APIRouter(prefix="/api/search", tags=["search"])


@router.post("", response_model=SearchResponse)
async def search(request: SearchRequest, q: Queries = Depends(get_queries)):
    return await q.search(request, origin="user")


@router.get("/suggest", response_model=list[Suggestion])
async def suggest(
    q: str = Query(..., min_length=1),
    field: str = "title",
    queries: Queries = Depends(get_queries),
):
    return await queries.suggest(q, field=field)


@router.get("/recent")
async def recent(
    limit: int = Query(50, ge=1, le=500),
    origin: Literal["user", "shadow", "all"] = "user",
    q: Queries = Depends(get_queries),
) -> list[dict[str, Any]]:
    """Останні пошукові запити (новіші першими) зі статусом "Знайдено" / "Пусто" / "Помилка"."""
    return await q.recent_queries(limit=limit, origin=origin)
