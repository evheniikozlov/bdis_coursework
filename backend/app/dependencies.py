"""Dependency Injection для FastAPI.

USE_STUBS=true -> in-memory стаби (без Docker)
USE_STUBS=false -> реальні реалізації
"""

from __future__ import annotations

from app.config import settings
from app.services.base import (
    ElasticServiceBase,
    MongoServiceBase,
    Neo4jServiceBase,
    RedisServiceBase,
)

_mongo: MongoServiceBase | None = None
_elastic: ElasticServiceBase | None = None
_neo4j: Neo4jServiceBase | None = None
_redis: RedisServiceBase | None = None


async def get_mongo_service() -> MongoServiceBase:
    global _mongo
    if _mongo is None:
        if settings.use_stubs:
            from app.services.stubs import MongoServiceStub

            _mongo = MongoServiceStub()
        else:
            from app.services.mongodb_service import MongoService  # type: ignore[attr-defined]

            _mongo = MongoService()
        await _mongo.startup()
    return _mongo


async def get_elastic_service() -> ElasticServiceBase:
    global _elastic
    if _elastic is None:
        if settings.use_stubs:
            from app.services.stubs import ElasticServiceStub

            _elastic = ElasticServiceStub()
        else:
            from app.services.elasticsearch_service import ElasticService  # type: ignore[attr-defined]

            _elastic = ElasticService()
        await _elastic.startup()
    return _elastic


async def get_neo4j_service() -> Neo4jServiceBase:
    global _neo4j
    if _neo4j is None:
        if settings.use_stubs:
            from app.services.stubs import Neo4jServiceStub

            _neo4j = Neo4jServiceStub()
        else:
            from app.services.neo4j_service import Neo4jService  # type: ignore[attr-defined]

            _neo4j = Neo4jService()
        await _neo4j.startup()
    return _neo4j


async def get_redis_service() -> RedisServiceBase:
    global _redis
    if _redis is None:
        if settings.use_stubs:
            from app.services.stubs import RedisServiceStub

            _redis = RedisServiceStub()
        else:
            from app.services.redis_service import RedisService  # type: ignore[attr-defined]

            _redis = RedisService()
        await _redis.startup()
    return _redis


async def shutdown_services() -> None:
    """Зупинити всі активні сервіси."""
    for svc in (_mongo, _elastic, _neo4j, _redis):
        if svc is not None:
            await svc.shutdown()
