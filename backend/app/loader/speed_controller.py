"""Контролер швидкості генератора.

Використовує Redis для зберігання поточної швидкості.
UI змінює швидкість через API, loader читає з Redis.
"""

from __future__ import annotations

import asyncio
import logging

from app.services.base import RedisServiceBase

log = logging.getLogger(__name__)


class SpeedController:

    def __init__(self, redis: RedisServiceBase) -> None:
        self._redis = redis

    async def get_delay(self, batch_size: int) -> float:
        speed = await self._redis.get_generator_speed()
        if speed <= 0:
            return 0.0
        return batch_size / speed

    async def wait(self, batch_size: int) -> None:
        delay = await self.get_delay(batch_size)
        if delay > 0:
            await asyncio.sleep(delay)
