"""Agent A — map-reduce по шардах, explain, порівняння запису 1 vs 3 шарди.

Тонкий роутер: уся логіка в app.services.cluster_service.
Недоступність MongoDB => 503 {"detail", "component": "mongo"} (docs/API.md).
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from app.application.queries import Queries
from app.dependencies import get_queries
from app.services.cluster_service import get_cluster_service

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class ShardWriteBenchRequest(BaseModel):
    # Значення поза межами обрізаються сервісом: n 1..50000, batch 1..5000, concurrency 1..16
    n: int = 5000
    batch: int = 500
    # Кількість батчів "у польоті" одночасно (1 = послідовно)
    concurrency: int = Field(1, description="1..16")


def _unavailable(op: str, e: Exception) -> JSONResponse:
    log.warning("analytics.%s: MongoDB недоступна: %s", op, e)
    return JSONResponse(
        status_code=503,
        content={"detail": f"MongoDB недоступна: {str(e)[:200]}", "component": "mongo"},
    )


@router.get("/mapreduce")
async def mapreduce(
    metric: Literal["topics", "duration", "guests", "years"] = Query("topics"),
    svc=Depends(get_cluster_service),
    q: Queries = Depends(get_queries),
) -> Any:
    """Map на кожній шарді (з SECONDARY) паралельно -> reduce у Python -> перевірка через mongos.

    Кеш stale-while-revalidate + single-flight (свіже 30 с): на 2 млн документів під записом один
    прохід займав до 39 с і насичував диск — повторні відкриття вкладки не мають запускати його знову.
    """
    try:
        return await q.swr_cached(f"analytics:mapreduce:{metric}", lambda: svc.mapreduce(metric))
    except PyMongoError as e:
        return _unavailable("mapreduce", e)


@router.get("/explain")
async def explain(
    kind: Literal["targeted", "scatter"] = Query("targeted"),
    show_id: str | None = Query(None),
    year: int | None = Query(None),
    svc=Depends(get_cluster_service),
    q: Queries = Depends(get_queries),
) -> Any:
    """explain("executionStats") через mongos: find({show_id}) (SINGLE_SHARD) vs find({year}) (SHARD_MERGE).

    План для тих самих параметрів не змінюється — кешується так само, як map-reduce.
    """
    try:
        return await q.swr_cached(f"analytics:explain:{kind}:{show_id or ''}:{year or ''}",
                                  lambda: svc.explain(kind, show_id, year))
    except PyMongoError as e:
        return _unavailable("explain", e)


@router.post("/shard-write-bench")
async def shard_write_bench(
    body: ShardWriteBenchRequest | None = None,
    svc=Depends(get_cluster_service),
) -> Any:
    """Запис n документів у нешардовану (1 шарда) та шардовану (3 шарди) колекції."""
    body = body or ShardWriteBenchRequest()
    try:
        return await svc.shard_write_bench(body.n, body.batch, body.concurrency)
    except PyMongoError as e:
        return _unavailable("shard_write_bench", e)
