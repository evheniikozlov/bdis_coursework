from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.application.queries import Queries
from app.dependencies import get_queries
from app.models.person import PersonDetail

router = APIRouter(prefix="/api/people", tags=["people"])


@router.get("/{person_id}", response_model=PersonDetail)
async def get_person(
    person_id: str,
    offset: int = Query(0, ge=0, description="Зсув у списку появ (нещодавно додані першими)"),
    limit: int = Query(100, ge=1, le=500, description="Скільки появ віддати"),
    q: Queries = Depends(get_queries),
):
    """Сторінка гостя/ведучого (Neo4j): загальна кількість появ, розподіл по подкастах і сторінка появ."""
    person = await q.person(person_id, offset=offset, limit=limit)
    if person is None:
        raise HTTPException(status_code=404, detail="Person not found")
    return person
