"""Логи: пошук у кільцевому буфері, SSE-стрім у реальному часі, рівні логування."""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.core.log_buffer import log_buffer
from app.core.logging_config import LEVELS, get_levels, set_level
from app.models.ops import LogLevelRequest

router = APIRouter(prefix="/api/logs", tags=["logs"])

HEARTBEAT_SEC = 15.0


def _level_no(level: str | None) -> int:
    if not level:
        return logging.NOTSET
    lvl = level.upper()
    if lvl not in LEVELS:
        raise HTTPException(status_code=422, detail=f"Невідомий рівень {level!r}; допустимі: {', '.join(LEVELS)}")
    return logging.getLevelName(lvl)


def _matches(item: dict, min_level: int, q: str | None, logger: str | None) -> bool:
    if min_level and logging.getLevelName(item["level"]) < min_level:
        return False
    if logger and not item["logger"].startswith(logger):
        return False
    if q:
        ql = q.lower()
        if ql not in item["message"].lower() and ql not in item["logger"].lower():
            return False
    return True


@router.get("")
async def get_logs(
    q: str | None = None,
    level: str | None = None,
    logger: str | None = None,
    limit: int = Query(200, ge=1, le=5000),
):
    """Пошук по буферу (останні 5000 записів): q — підрядок без урахування регістру,
    level — мінімальний рівень, logger — префікс імені логера. Новіші — останні."""
    min_level = _level_no(level)
    items = [x for x in log_buffer.snapshot() if _matches(x, min_level, q, logger)]
    return items[-limit:]


@router.get("/stream")
async def stream_logs(request: Request, level: str | None = None, q: str | None = None, logger: str | None = None):
    """SSE: `event: log` + `data: {ts, level, logger, message}`; heartbeat-коментар кожні 15 с."""
    min_level = _level_no(level)
    sub = log_buffer.subscribe(min_level=min_level)

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    item = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_SEC)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": heartbeat\n\n"
                    continue
                if not _matches(item, min_level, q, logger):
                    continue
                data = json.dumps(item, ensure_ascii=False)
                yield f"event: log\nid: {item.get('seq', '')}\ndata: {data}\n\n"
        finally:
            log_buffer.unsubscribe(sub)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/level")
async def get_level():
    return get_levels()


@router.put("/level")
async def put_level(req: LogLevelRequest):
    try:
        return set_level(req.level, req.logger)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
