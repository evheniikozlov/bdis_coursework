"""Керування генератором даних (запис у MongoDB → ES ‖ Neo4j)."""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends

from app.dependencies import get_generator
from app.loader.data_loader import GeneratorController
from app.models.ops import SpeedRequest

log = logging.getLogger("app.routers.generator")

router = APIRouter(prefix="/api/generator", tags=["generator"])


@router.post("/speed")
async def set_speed(req: SpeedRequest, gen: GeneratorController = Depends(get_generator)):
    """Швидкість (записів/с), обрізається до 10..5000; діє на запущений генератор < 1 с."""
    return {"speed": await gen.set_speed(req.speed)}


@router.get("/speed")
async def get_speed(gen: GeneratorController = Depends(get_generator)):
    return {"speed": await gen.get_speed()}


@router.post("/start")
async def start_generator(gen: GeneratorController = Depends(get_generator)):
    return await gen.start()


@router.post("/stop")
async def stop_generator(gen: GeneratorController = Depends(get_generator)):
    return await gen.stop()


@router.post("/reset")
async def reset_data(gen: GeneratorController = Depends(get_generator)):
    await gen.reset()
    return {"status": "reset"}


@router.get("/status")
async def generator_status(gen: GeneratorController = Depends(get_generator)):
    """{running, speed, total_loaded, error, offset, cycle, paused_reason} + actual_rps, batch_size, ..."""
    await gen.get_speed()  # оновити швидкість з Redis, якщо генератор не працює
    return gen.status()


class BackpressureRequest(BaseModel):
    slo_ms: float = Field(..., ge=20, le=10_000)


@router.post("/backpressure")
async def set_backpressure(req: BackpressureRequest, gen: GeneratorController = Depends(get_generator)):
    """SLO часу запису батчу для backpressure (AIMD). Менше значення — генератор раніше пригальмовує."""
    gen.speed_ctl.slo_ms = req.slo_ms
    return gen.speed_ctl.bp_status()
