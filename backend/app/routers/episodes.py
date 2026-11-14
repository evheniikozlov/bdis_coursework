from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.dependencies import get_elastic_service, get_mongo_service, get_neo4j_service
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.common import PaginatedResponse
from app.models.show import ShowDetail
from app.services.base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase

router = APIRouter(prefix="/api", tags=["episodes"])


@router.get("/episodes", response_model=PaginatedResponse[EpisodeListItem])
async def list_episodes(
    topic: str | None = None,
    language: str | None = None,
    year: int | None = None,
    min_duration: int | None = None,
    max_duration: int | None = None,
    page: int = 1,
    page_size: int = 20,
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    return await mongo.list_episodes(
        topic=topic,
        language=language,
        year=year,
        min_duration=min_duration,
        max_duration=max_duration,
        page=page,
        page_size=page_size,
    )


@router.post("/episodes", response_model=Episode, status_code=201)
async def create_episode(
    episode: EpisodeCreate,
    mongo: MongoServiceBase = Depends(get_mongo_service),
    elastic: ElasticServiceBase = Depends(get_elastic_service),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
):
    result = await mongo.create_episode(episode)
    data = episode.model_dump()
    await elastic.index_episode(data)
    await neo4j.upsert_episode_graph(data)
    return result


@router.get("/episodes/{episode_id}", response_model=EpisodeCard)
async def get_episode(
    episode_id: str,
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    ep = await mongo.get_episode(episode_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return ep


@router.put("/episodes/{episode_id}", response_model=Episode)
async def update_episode(
    episode_id: str,
    updates: dict[str, Any],
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    ep = await mongo.update_episode(episode_id, updates)
    if ep is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return ep


@router.delete("/episodes/{episode_id}", status_code=204)
async def delete_episode(
    episode_id: str,
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    deleted = await mongo.delete_episode(episode_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Episode not found")


@router.get("/shows/{show_id}", response_model=ShowDetail)
async def get_show(
    show_id: str,
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    show = await mongo.get_show(show_id)
    if show is None:
        raise HTTPException(status_code=404, detail="Show not found")
    return show


@router.get("/aggregations/topics")
async def count_by_topic(
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    return await mongo.count_by_topic()


@router.get("/aggregations/duration")
async def avg_duration_by_topic(
    mongo: MongoServiceBase = Depends(get_mongo_service),
):
    return await mongo.avg_duration_by_topic()
