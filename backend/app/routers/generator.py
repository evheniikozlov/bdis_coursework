from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.dependencies import get_elastic_service, get_mongo_service, get_neo4j_service, get_redis_service
from app.loader.data_loader import DataLoader
from app.models.stats import GeneratorStatus
from app.services.base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/generator", tags=["generator"])

_loader: DataLoader | None = None
_task: asyncio.Task | None = None


class SpeedRequest(BaseModel):
    speed: int  # records per second


@router.post("/speed")
async def set_speed(
    req: SpeedRequest,
    redis: RedisServiceBase = Depends(get_redis_service),
):
    await redis.set_generator_speed(req.speed)
    return {"speed": req.speed}


@router.get("/speed")
async def get_speed(
    redis: RedisServiceBase = Depends(get_redis_service),
):
    speed = await redis.get_generator_speed()
    return {"speed": speed}


@router.post("/start")
async def start_generator(
    mongo: MongoServiceBase = Depends(get_mongo_service),
    elastic: ElasticServiceBase = Depends(get_elastic_service),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
    redis: RedisServiceBase = Depends(get_redis_service),
):
    global _loader, _task
    if _task is not None and not _task.done():
        return {"status": "already_running"}

    _loader = DataLoader(mongo, elastic, neo4j, redis)
    _task = asyncio.create_task(_loader.run())
    log.info("Generator started")
    return {"status": "started"}


@router.post("/stop")
async def stop_generator():
    global _loader, _task
    if _loader is not None:
        _loader.stop()
    if _task is not None and not _task.done():
        _task.cancel()
    log.info("Generator stopped")
    return {"status": "stopped"}


@router.post("/reset")
async def reset_data(
    mongo: MongoServiceBase = Depends(get_mongo_service),
    elastic: ElasticServiceBase = Depends(get_elastic_service),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
    redis: RedisServiceBase = Depends(get_redis_service),
):
    global _loader, _task
    if _task is not None and not _task.done():
        if _loader is not None:
            _loader.stop()
        _task.cancel()
    _loader = None
    _task = None

    await mongo.drop_all()
    await elastic.drop_all()
    await neo4j.drop_all()
    await redis.invalidate("")
    await redis.reset_stats()
    log.info("All data reset")
    return {"status": "reset"}


@router.get("/status", response_model=GeneratorStatus)
async def generator_status(
    redis: RedisServiceBase = Depends(get_redis_service),
):
    speed = await redis.get_generator_speed()
    running = _task is not None and not _task.done()
    return GeneratorStatus(running=running, speed=speed, total_loaded=_loader.total_loaded if _loader else 0)
