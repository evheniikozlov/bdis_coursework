from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_elastic_service, get_redis_service
from app.models.search import SearchRequest, SearchResponse, Suggestion
from app.services.base import ElasticServiceBase, RedisServiceBase

router = APIRouter(prefix="/api/search", tags=["search"])


@router.post("", response_model=SearchResponse)
async def search(
    request: SearchRequest,
    redis: RedisServiceBase = Depends(get_redis_service),
    elastic: ElasticServiceBase = Depends(get_elastic_service),
):
    # Ключ кешу враховує всі параметри запиту
    cache_key = f"{request.query}|{request.topic}|{request.year}|{request.min_duration}|{request.max_duration}|{request.page}|{request.page_size}"

    await redis.incr_stat("total_queries")

    # Перевірити кеш
    cached = await redis.get_cached(cache_key)
    if cached is not None:
        await redis.incr_stat("cache_hits")
        return SearchResponse(**cached)

    await redis.incr_stat("cache_misses")

    # Пошук в Elasticsearch
    result = await elastic.search(request)

    # Зберегти в кеш
    await redis.set_cached(cache_key, result.model_dump())

    return result


@router.get("/suggest", response_model=list[Suggestion])
async def suggest(
    q: str = Query(..., min_length=1),
    field: str = "title",
    elastic: ElasticServiceBase = Depends(get_elastic_service),
):
    return await elastic.suggest(q, field=field)
