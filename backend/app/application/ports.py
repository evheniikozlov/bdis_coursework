"""Порт "постачальник сервісів" для шару застосунку та фонових задач.

Шар застосунку не знає, звідки беруться адаптери: у застосунку це
ServiceRegistry (app.dependencies) з лінивим відмовостійким стартом,
у тестах — StaticProvider з готовими стабами.
"""

from __future__ import annotations

from typing import Any, Protocol

from app.core.errors import ComponentUnavailable
from app.services.base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase


class ServiceProvider(Protocol):
    async def mongo(self) -> MongoServiceBase: ...

    async def elastic(self) -> ElasticServiceBase: ...

    async def neo4j(self) -> Neo4jServiceBase: ...

    async def redis(self) -> RedisServiceBase: ...

    async def get(self, component: str) -> Any: ...

    async def try_get(self, component: str) -> Any | None: ...


class StaticProvider:
    """Провайдер з уже створених сервісів (тести, скрипти)."""

    def __init__(
        self,
        mongo: MongoServiceBase | None = None,
        elastic: ElasticServiceBase | None = None,
        neo4j: Neo4jServiceBase | None = None,
        redis: RedisServiceBase | None = None,
    ) -> None:
        self.services: dict[str, Any] = {"mongo": mongo, "elastic": elastic, "neo4j": neo4j, "redis": redis}

    async def get(self, component: str) -> Any:
        svc = self.services.get(component)
        if svc is None:
            raise ComponentUnavailable(component)
        return svc

    async def try_get(self, component: str) -> Any | None:
        return self.services.get(component)

    async def mongo(self) -> MongoServiceBase:
        return await self.get("mongo")

    async def elastic(self) -> ElasticServiceBase:
        return await self.get("elastic")

    async def neo4j(self) -> Neo4jServiceBase:
        return await self.get("neo4j")

    async def redis(self) -> RedisServiceBase:
        return await self.get("redis")
