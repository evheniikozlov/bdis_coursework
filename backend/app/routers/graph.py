from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_neo4j_service
from app.services.base import Neo4jServiceBase

router = APIRouter(prefix="/api", tags=["graph"])


# --- Рекомендації ---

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


# --- Графові запити (багаторівневі зв'язки) ---

@router.get("/graph/collaborations/{person_id}")
async def collaboration_graph(
    person_id: str,
    depth: int = 2,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> dict[str, Any]:
    return await neo4j.collaboration_graph(person_id, depth=depth)


@router.get("/graph/search-persons")
async def search_persons(
    name: str = Query(..., min_length=1),
    limit: int = 20,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> list[dict[str, Any]]:
    """Пошук гостей по імені (Person → Episode → Show)."""
    return await neo4j.search_persons(name, limit=limit)


@router.get("/graph/common-guests")
async def common_guests(
    show1: str = Query(...),
    show2: str = Query(...),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> list[dict[str, Any]]:
    """Спільні гості між двома шоу (Show←Episode←Person→Episode→Show, 4 рівні)."""
    return await neo4j.common_guests(show1, show2)


@router.get("/graph/shortest-path")
async def shortest_path(
    person1: str = Query(...),
    person2: str = Query(...),
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> dict[str, Any]:
    """Найкоротший шлях між двома гостями через спільні епізоди (shortestPath)."""
    return await neo4j.shortest_path(person1, person2)


@router.get("/graph/top-guests")
async def top_guests(
    limit: int = 20,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> list[dict[str, Any]]:
    """Топ гостей по різноманітності шоу (Person→Episode→Show, 3 рівні)."""
    return await neo4j.top_guests(limit=limit)


@router.get("/graph/shows")
async def list_shows(
    topic: str | None = None,
    limit: int = 50,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
) -> list[dict[str, Any]]:
    """Список шоу зі статистикою (к-сть епізодів та гостей)."""
    return await neo4j.list_shows(topic=topic, limit=limit)
