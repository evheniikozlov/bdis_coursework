from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import get_elastic_service, get_mongo_service, get_neo4j_service, get_redis_service
from app.models.stats import CacheStats, GeneratorStatus, SystemStats
from app.services.base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("", response_model=SystemStats)
async def get_stats(
    mongo: MongoServiceBase = Depends(get_mongo_service),
    elastic: ElasticServiceBase = Depends(get_elastic_service),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
    redis: RedisServiceBase = Depends(get_redis_service),
):
    mongo_count = await mongo.total_count()
    elastic_count = await elastic.total_indexed()
    neo4j_nodes = await neo4j.total_nodes()
    cache_stats = await redis.get_stats()
    speed = await redis.get_generator_speed()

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
