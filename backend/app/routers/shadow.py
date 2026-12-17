"""Тіньовий читач — фонове навантаження читанням (керування з UI)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import get_shadow
from app.loader.shadow_reader import ShadowReader
from app.models.ops import ShadowConfigRequest

router = APIRouter(prefix="/api/shadow", tags=["shadow"])


@router.get("")
async def get_shadow_config(sr: ShadowReader = Depends(get_shadow)):
    return sr.config()


@router.post("")
async def set_shadow_config(req: ShadowConfigRequest, sr: ShadowReader = Depends(get_shadow)):
    """rps обрізається до 0..200 (0 — зупинка), repeat_ratio до 0..0.2."""
    return await sr.configure(rps=req.rps, repeat_ratio=req.repeat_ratio)
