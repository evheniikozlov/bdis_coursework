"""Адміністрування відмовостійкості: глибокий health-check, outbox, resync."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.application.queries import Queries
from app.dependencies import get_outbox, get_queries, get_reconciler, get_shard_writer
from app.loader.outbox import Outbox
from app.loader.reconciler import Reconciler

router = APIRouter(prefix="/api", tags=["admin"])


@router.get("/health/deep")
async def health_deep(q: Queries = Depends(get_queries)):
    """Паралельний ping MongoDB / Elasticsearch / Neo4j / Redis (таймаут 2 с кожен)."""
    return await q.health_deep()


@router.get("/admin/outbox")
async def outbox_info(ob: Outbox = Depends(get_outbox), rec: Reconciler = Depends(get_reconciler)):
    info = await ob.info()
    return {
        "elastic": info["elastic"],
        "neo4j": info["neo4j"],
        "reconciler_running": rec.running,
        "max_size": info["max_size"],
        "drained_total": rec.drained_total,
    }


@router.post("/admin/resync/{db}")
async def start_resync(db: Literal["elastic", "neo4j"], rec: Reconciler = Depends(get_reconciler)):
    started = rec.start_resync(db)
    return {"status": "started" if started else "already_running"}


@router.get("/admin/resync")
async def resync_status(rec: Reconciler = Depends(get_reconciler)):
    return rec.resync_status


# --- Черга запису перед MongoDB по шардах (loader/shard_writer.py) ---

_NO_WRITER = {"enabled": False, "reason": "USE_STUBS=true — шард немає", "shards": [], "blocked": None}


@router.get("/admin/mongo-queue")
async def mongo_queue(w=Depends(get_shard_writer)):
    return w.status() if w is not None else _NO_WRITER


class QueueLimit(BaseModel):
    limit: int = Field(..., ge=100, le=1_000_000)


@router.post("/admin/mongo-queue/limit")
async def mongo_queue_limit(body: QueueLimit, w=Depends(get_shard_writer)):
    if w is None:
        raise HTTPException(409, "Черги шард вимкнені (USE_STUBS=true)")
    return {"max_queue": await w.set_limit(body.limit)}


@router.post("/admin/mongo-queue/{shard}/{action}")
async def mongo_queue_action(shard: str, action: Literal["clear", "disk", "redistribute"],
                             w=Depends(get_shard_writer)):
    """Рішення адміністратора при переповненні черги шарди."""
    if w is None:
        raise HTTPException(409, "Черги шард вимкнені (USE_STUBS=true)")
    try:
        return await w.action(shard, action)
    except KeyError:
        raise HTTPException(404, f"Невідома шарда {shard}")
    except RuntimeError as e:
        raise HTTPException(409, str(e))


# --- Fault injection: імітація відмови файлу логів (демонстрація "відключення файлів") ---


class FaultToggle(BaseModel):
    enabled: bool


@router.post("/admin/fault/logfile")
async def fault_logfile(body: FaultToggle):
    from app.core.resilient_file import file_handlers

    hs = file_handlers()
    for h in hs:
        h.set_fault(body.enabled)
    logging.getLogger("app.admin").warning(
        "Fault injection: відмова файлу логів %s", "УВІМКНЕНА" if body.enabled else "вимкнена")
    return {"handlers": [h.status() for h in hs]}
