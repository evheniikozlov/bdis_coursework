from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.dependencies import get_neo4j_service
from app.services.base import Neo4jServiceBase

router = APIRouter(prefix="/api", tags=["graph"])


@router.get("/recommendations/by-topic/{show_id}")
async def recommend_by_topic(
    show_id: str,
    limit: int = 5,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> list[dict[str, Any]]:
    return await neo4j.recommend_by_topic(show_id, limit=limit)


@router.get("/recommendations/by-guest/{episode_id}")
async def recommend_by_guest(
    episode_id: str,
    limit: int = 5,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> list[dict[str, Any]]:
    return await neo4j.recommend_by_guest(episode_id, limit=limit)


@router.get("/graph/collaborations/{person_id}")
async def collaboration_graph(
    person_id: str,
    depth: int = 2,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> dict[str, Any]:
    return await neo4j.collaboration_graph(person_id, depth=depth)
