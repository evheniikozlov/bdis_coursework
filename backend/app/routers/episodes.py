"""Каталог епізодів і шоу. Читання → Queries (MongoDB), запис → Commands
(MongoDB → ES ‖ Neo4j з outbox, інвалідація кешу)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.application.commands import Commands
from app.application.queries import Queries
from app.dependencies import get_commands, get_queries
from app.models.common import PaginatedResponse
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.show import ShowDetail

router = APIRouter(prefix="/api", tags=["episodes"])


@router.get("/episodes", response_model=PaginatedResponse[EpisodeListItem])
async def list_episodes(
    topic: str | None = None,
    year: int | None = None,
    min_duration: int | None = Query(None, ge=0),
    max_duration: int | None = Query(None, ge=0),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    q: Queries = Depends(get_queries),
):
    return await q.list_episodes(
        topic=topic, year=year, min_duration=min_duration, max_duration=max_duration,
        page=page, page_size=page_size,
    )


@router.post("/episodes", response_model=Episode, status_code=201)
async def create_episode(episode: EpisodeCreate, c: Commands = Depends(get_commands)):
    return await c.create_episode(episode)


@router.get("/episodes/{episode_id}", response_model=EpisodeCard)
async def get_episode(episode_id: str, q: Queries = Depends(get_queries)):
    ep = await q.get_episode(episode_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return ep


@router.put("/episodes/{episode_id}", response_model=Episode)
async def update_episode(episode_id: str, updates: dict[str, Any], c: Commands = Depends(get_commands)):
    ep = await c.update_episode(episode_id, updates)
    if ep is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return ep


@router.delete("/episodes/{episode_id}", status_code=204)
async def delete_episode(episode_id: str, c: Commands = Depends(get_commands)):
    if not await c.delete_episode(episode_id):
        raise HTTPException(status_code=404, detail="Episode not found")
    return Response(status_code=204)


@router.get("/shows/{show_id}", response_model=ShowDetail)
async def get_show(show_id: str, q: Queries = Depends(get_queries)):
    show = await q.get_show(show_id)
    if show is None:
        raise HTTPException(status_code=404, detail="Show not found")
    return show


@router.get("/aggregations/topics")
async def count_by_topic(q: Queries = Depends(get_queries)):
    return await q.count_by_topic()


@router.get("/aggregations/duration")
async def avg_duration_by_topic(q: Queries = Depends(get_queries)):
    return await q.avg_duration_by_topic()
