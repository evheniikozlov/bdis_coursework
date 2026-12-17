"""Живі метрики для UI (опитування раз на секунду): запис, читання, кеш, процес."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import psutil
from fastapi import APIRouter, Depends

from app.application.queries import Queries
from app.core.metrics import metrics
from app.dependencies import get_generator, get_outbox, get_queries, get_shadow, get_shard_writer
from app.loader.data_loader import GeneratorController
from app.loader.outbox import Outbox
from app.loader.shadow_reader import ShadowReader

router = APIRouter(prefix="/api/metrics", tags=["metrics"])

_proc = psutil.Process()
_proc.cpu_percent(None)  # перший виклик завжди 0 — "прогріваємо"

# Стан кешу Redis (SCAN ключів) не рахуємо частіше ніж раз на 2 с
_CACHE_TTL = 2.0
_cache_snapshot: dict[str, Any] = {"ts": 0.0, "data": {"available": False}}
_cache_lock = asyncio.Lock()


async def _cache_info(q: Queries) -> dict[str, Any]:
    now = time.monotonic()
    if now - _cache_snapshot["ts"] < _CACHE_TTL or _cache_lock.locked():
        return _cache_snapshot["data"]
    async with _cache_lock:
        _cache_snapshot["data"] = await q.cache_info()
        _cache_snapshot["ts"] = time.monotonic()
    return _cache_snapshot["data"]


@router.get("/live")
async def live(
    q: Queries = Depends(get_queries),
    gen: GeneratorController = Depends(get_generator),
    ob: Outbox = Depends(get_outbox),
    sr: ShadowReader = Depends(get_shadow),
    sw=Depends(get_shard_writer),
):
    if not gen.running:
        await gen.get_speed()  # target_rps — актуальне значення слайдера з Redis
    st = gen.status()
    redis_cache = await _cache_info(q)
    local_cache = metrics.cache_summary()
    if redis_cache.get("available"):
        cache = {k: redis_cache[k] for k in ("hits", "misses", "hit_rate", "keys", "epoch")}
    else:  # Redis недоступний — показуємо лічильники процесу за останні 10 с
        cache = {**local_cache, "keys": 0, "epoch": 0}
    cache["recent_hit_rate"] = local_cache["hit_rate"]
    cache["available"] = bool(redis_cache.get("available"))

    shadow_cfg = sr.config()
    mem = _proc.memory_info()
    return {
        "ts": round(time.time(), 3),
        "write": {
            "running": st["running"],
            "target_rps": st["speed"],
            "actual_rps": metrics.write_rps("mongo"),
            "total_written": st["total_loaded"],
            "per_db": metrics.write_summary(),
            "paused_reason": st["paused_reason"],
            "outbox": {
                "elastic": ob.cached_size("elastic"),
                "neo4j": ob.cached_size("neo4j"),
                "needs_resync": dict(ob.needs_resync),
            },
            # черга перед MongoDB по шардах: швидкість запису кожної шарди, розмір черги, переповнення
            "mongo_queue": sw.status() if sw is not None else None,
            "batch_size": st["batch_size"],
            "backpressure": st["backpressure"],
            "cycle": st["cycle"],
            "offset": st["offset"],
            "error": st["error"],
        },
        "read": metrics.read_summary(),
        "api": metrics.api_summary(),
        "shadow": {
            "running": shadow_cfg["running"],
            "target_rps": shadow_cfg["rps"],
            "actual_rps": shadow_cfg["actual_rps"],
            "repeat_ratio": shadow_cfg["repeat_ratio"],
            "actual_repeat_ratio": shadow_cfg["actual_repeat_ratio"],
            "dropped": shadow_cfg["dropped"],
            "errors": shadow_cfg["errors"],
        },
        "cache": cache,
        "process": {
            "cpu_percent": round(_proc.cpu_percent(None), 1),
            "rss_mb": round(mem.rss / (1024 * 1024), 1),
        },
        "series": metrics.series(),
    }
