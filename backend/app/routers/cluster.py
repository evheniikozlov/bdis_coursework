"""Agent A — топологія MongoDB-кластера (replica sets, шарди, mongos).

Тонкий роутер: уся логіка в app.services.cluster_service.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.services.cluster_service import get_cluster_service

router = APIRouter(prefix="/api/cluster", tags=["cluster"])


@router.get("/topology")
async def cluster_topology(svc=Depends(get_cluster_service)) -> dict[str, Any]:
    """Стан усіх серверів / replica set-ів / mongos / шард (кеш ~1 с, ніколи не падає)."""
    return await svc.topology()
