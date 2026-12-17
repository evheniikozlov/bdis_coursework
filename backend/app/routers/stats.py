from __future__ import annotations

from fastapi import APIRouter, Depends

from app.application.queries import Queries
from app.dependencies import get_generator, get_queries, get_redis_service
from app.loader.data_loader import GeneratorController
from app.models.stats import CacheStats, GeneratorStatus, SystemStats
from app.services.base import RedisServiceBase

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("", response_model=SystemStats)
async def get_stats(q: Queries = Depends(get_queries), gen: GeneratorController = Depends(get_generator)):
    # Лічильники всіх БД паралельно з таймаутами — недоступна БД дає нулі, а не 500
    c = await q.system_counts()
    st = gen.status()
    return SystemStats(
        total_records=c["mongo_count"],
        mongo_count=c["mongo_count"],
        elastic_count=c["elastic_count"],
        neo4j_nodes=c["neo4j_nodes"],
        cache=c["cache"],
        generator=GeneratorStatus(
            running=st["running"],
            speed=c["speed"] if c["speed"] is not None else st["speed"],
            total_loaded=c["mongo_count"],
            error=st["error"],
            offset=st["offset"],
            cycle=st["cycle"],
            paused_reason=st["paused_reason"],
        ),
    )


@router.get("/cache", response_model=CacheStats)
async def get_cache_stats(redis: RedisServiceBase = Depends(get_redis_service)):
    return await redis.get_stats()
