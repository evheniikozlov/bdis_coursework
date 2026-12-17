"""DTO для операційних ендпоінтів: генератор, тіньовий читач, логи."""

from __future__ import annotations

from pydantic import BaseModel


class SpeedRequest(BaseModel):
    speed: int  # записів/с; обрізається до settings.generator_min_speed..generator_max_speed


class ShadowConfigRequest(BaseModel):
    rps: float | None = None  # 0..settings.shadow_max_rps; 0 — зупинка
    repeat_ratio: float | None = None  # 0..settings.shadow_max_repeat_ratio


class LogLevelRequest(BaseModel):
    level: str  # DEBUG | INFO | WARNING | ERROR | CRITICAL
    logger: str | None = None  # None / "root" — кореневий логер
