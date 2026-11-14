from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.dependencies import get_neo4j_service
from app.models.person import PersonDetail
from app.services.base import Neo4jServiceBase

router = APIRouter(prefix="/api/people", tags=["people"])


@router.get("/{person_id}", response_model=PersonDetail)
async def get_person(
    person_id: str,
    neo4j: Neo4jServiceBase = Depends(get_neo4j_service),
):
    person = await neo4j.get_person_detail(person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Person not found")
    return person
