from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from app.dependencies import get_elastic_service, get_mongo_service, get_neo4j_service, get_redis_service
from app.models.stats import CacheStats, GeneratorStatus, SystemStats
from app.services.base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("", response_model=SystemStats)
async def get_stats(
    mongo: MongoServiceBase = Depends(get_mongo_service),
    elastic: ElasticServiceBase = Depends(get_elastic_service),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
    redis: RedisServiceBase = Depends(get_redis_service),
):
    # Кожен сервіс може бути тимчасово недоступний — не валимо весь ендпоінт
    try:
        mongo_count = await mongo.total_count()
    except Exception:
        log.warning("MongoDB unavailable for stats")
        mongo_count = 0

    try:
        elastic_count = await elastic.total_indexed()
    except Exception:
        log.warning("Elasticsearch unavailable for stats")
        elastic_count = 0

    try:
        neo4j_nodes = await neo4j.total_nodes()
    except Exception:
        log.warning("Neo4j unavailable for stats")
        neo4j_nodes = {"persons": 0, "episodes": 0, "shows": 0}

    try:
        cache_stats = await redis.get_stats()
    except Exception:
        log.warning("Redis unavailable for stats")
        cache_stats = CacheStats(total_queries=0, cache_hits=0, cache_misses=0, hit_rate=0.0)

    try:
        speed = await redis.get_generator_speed()
    except Exception:
        speed = 0

    return SystemStats(
        total_records=mongo_count,
        mongo_count=mongo_count,
        elastic_count=elastic_count,
        neo4j_nodes=neo4j_nodes,
        cache=cache_stats,
        generator=GeneratorStatus(
            running=False,
            speed=speed,
            total_loaded=mongo_count,
        ),
    )


@router.get("/cache", response_model=CacheStats)
async def get_cache_stats(
    redis: RedisServiceBase = Depends(get_redis_service),
):
    return await redis.get_stats()
