"""Dependency Injection для FastAPI (композиційний корінь застосунку).

USE_STUBS=true  -> in-memory стаби (без Docker)
USE_STUBS=false -> реальні адаптери (MongoDB, Elasticsearch, Neo4j, Redis)

Відмовостійкий старт: якщо startup() сервісу впав (БД ще не піднялась),
застосунок НЕ падає. Слот сервісу запам'ятовує помилку, логує WARNING і
повторює startup лениво — на наступному зверненні, але не частіше ніж через
backoff (1 → 2 → 4 … 15 с). Поки сервіс недоступний, звернення до нього
одразу кидають ComponentUnavailable (→ HTTP 503 або деградація).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from app.config import settings
from app.core.errors import ComponentUnavailable
from app.services.base import (
    ElasticServiceBase,
    MongoServiceBase,
    Neo4jServiceBase,
    RedisServiceBase,
)

log = logging.getLogger(__name__)

STARTUP_TIMEOUT_SEC = 10.0
BACKOFF_START_SEC = 1.0
BACKOFF_MAX_SEC = 15.0


def _factory(component: str) -> Callable[[], Any]:
    def make() -> Any:
        if settings.use_stubs:
            from app.services import stubs

            return {
                "mongo": stubs.MongoServiceStub,
                "elastic": stubs.ElasticServiceStub,
                "neo4j": stubs.Neo4jServiceStub,
                "redis": stubs.RedisServiceStub,
            }[component]()
        if component == "mongo":
            from app.services.mongodb_service import MongoService

            return MongoService()
        if component == "elastic":
            from app.services.elasticsearch_service import ElasticService

            return ElasticService()
        if component == "neo4j":
            from app.services.neo4j_service import Neo4jService

            return Neo4jService()
        from app.services.redis_service import RedisService

        return RedisService()

    return make


class ServiceSlot:
    """Лінива ініціалізація одного сервісу з повтором startup() після збою."""

    def __init__(self, component: str, factory: Callable[[], Any]) -> None:
        self.component = component
        self._factory = factory
        self.instance: Any | None = None
        self.started = False
        self.last_error: str | None = None
        self._next_attempt = 0.0
        self._backoff = BACKOFF_START_SEC
        self._lock = asyncio.Lock()

    async def get(self) -> Any:
        if self.started and self.instance is not None:
            return self.instance
        now = time.monotonic()
        # Хтось уже пробує підключитись або ще не минув backoff — не блокуємо запит
        if now < self._next_attempt or self._lock.locked():
            raise ComponentUnavailable(self.component, self.last_error or f"{self.component}: ініціалізація")
        async with self._lock:
            if self.started and self.instance is not None:
                return self.instance
            inst = self.instance if self.instance is not None else self._factory()
            try:
                await asyncio.wait_for(inst.startup(), timeout=STARTUP_TIMEOUT_SEC)
            except Exception as e:  # noqa: BLE001 — будь-яка помилка старту = недоступно
                self.last_error = f"{self.component}: startup failed: {e.__class__.__name__}: {e}"[:300]
                self._next_attempt = time.monotonic() + self._backoff
                log.warning(
                    "%s недоступний під час старту (%s); повтор через %.0f с",
                    self.component, self.last_error, self._backoff,
                )
                self._backoff = min(self._backoff * 2, BACKOFF_MAX_SEC)
                # Звільнити ресурси частково створеного клієнта; наступна спроба — з нуля
                try:
                    await asyncio.wait_for(inst.shutdown(), timeout=2)
                except Exception:
                    pass
                self.instance = None
                raise ComponentUnavailable(self.component, self.last_error) from e
            self.instance = inst
            self.started = True
            self.last_error = None
            self._backoff = BACKOFF_START_SEC
            log.info("Сервіс %s ініціалізовано (%s)", self.component, inst.__class__.__name__)
            return inst

    async def try_get(self) -> Any | None:
        try:
            return await self.get()
        except ComponentUnavailable:
            return None

    async def shutdown(self) -> None:
        if self.instance is not None:
            try:
                await self.instance.shutdown()
            except Exception as e:
                log.warning("Помилка зупинки %s: %s", self.component, e)
        self.instance = None
        self.started = False


class ServiceRegistry:
    """Порт-провайдер: шар застосунку та фонові задачі отримують адаптери тільки звідси."""

    COMPONENTS = ("mongo", "elastic", "neo4j", "redis")

    def __init__(self) -> None:
        self.slots = {c: ServiceSlot(c, _factory(c)) for c in self.COMPONENTS}

    async def mongo(self) -> MongoServiceBase:
        return await self.slots["mongo"].get()

    async def elastic(self) -> ElasticServiceBase:
        return await self.slots["elastic"].get()

    async def neo4j(self) -> Neo4jServiceBase:
        return await self.slots["neo4j"].get()

    async def redis(self) -> RedisServiceBase:
        return await self.slots["redis"].get()

    async def get(self, component: str) -> Any:
        return await self.slots[component].get()

    async def try_get(self, component: str) -> Any | None:
        return await self.slots[component].try_get()

    async def warmup(self) -> None:
        """Спроба ініціалізувати всі сервіси паралельно (не кидає винятків)."""
        await asyncio.gather(*(s.try_get() for s in self.slots.values()))

    def status(self) -> dict[str, dict[str, Any]]:
        return {c: {"started": s.started, "error": s.last_error} for c, s in self.slots.items()}

    async def shutdown(self) -> None:
        for s in self.slots.values():
            await s.shutdown()


registry = ServiceRegistry()


# ---------------------------------------------------------------------------
# Фонові компоненти та шар застосунку (синглтони процесу)
# ---------------------------------------------------------------------------

from app.application.commands import Commands  # noqa: E402
from app.application.queries import Queries  # noqa: E402
from app.loader.data_loader import GeneratorController  # noqa: E402
from app.loader.outbox import Outbox  # noqa: E402
from app.loader.reconciler import Reconciler  # noqa: E402
from app.loader.shadow_reader import ShadowReader  # noqa: E402
from app.loader.shard_writer import ShardedWriter, ShardHealth  # noqa: E402

outbox = Outbox(registry)
commands = Commands(registry, outbox)
queries = Queries(registry, outbox)
generator = GeneratorController(registry, commands, outbox)
reconciler = Reconciler(registry, outbox, commands)
shadow = ShadowReader(queries, registry)

# Черга запису перед MongoDB по шардах — лише для реального кластера (на стабах шард немає)
shard_writer: ShardedWriter | None = None
if not settings.use_stubs:
    from app.services.cluster_service import parse_replica_sets  # noqa: E402

    shard_writer = ShardedWriter(
        registry,
        fanout=commands.ingest_secondary,
        health=ShardHealth(parse_replica_sets(settings.mongo_replica_sets)),
    )
    commands.writer = shard_writer


# ---------------------------------------------------------------------------
# FastAPI Depends
# ---------------------------------------------------------------------------


async def get_mongo_service() -> MongoServiceBase:
    return await registry.mongo()


async def get_elastic_service() -> ElasticServiceBase:
    return await registry.elastic()


async def get_neo4j_service() -> Neo4jServiceBase:
    return await registry.neo4j()


async def get_redis_service() -> RedisServiceBase:
    return await registry.redis()


def get_queries() -> Queries:
    return queries


def get_commands() -> Commands:
    return commands


def get_generator() -> GeneratorController:
    return generator


def get_reconciler() -> Reconciler:
    return reconciler


def get_shadow() -> ShadowReader:
    return shadow


def get_outbox() -> Outbox:
    return outbox


def get_shard_writer() -> ShardedWriter | None:
    return shard_writer


async def start_background() -> None:
    """Викликається з lifespan: прогрів сервісів (у фоні) + reconciler."""
    asyncio.get_running_loop().create_task(registry.warmup(), name="services-warmup")
    reconciler.start()
    if shard_writer is not None:
        shard_writer.start()
    await shadow.restore_config()


async def shutdown_services() -> None:
    """Зупинити фонові задачі та всі активні сервіси."""
    log.info("Graceful shutdown: зупиняю тіньовий читач, генератор (дописує поточний батч), черги шард, reconciler")
    await shadow.stop()
    await generator.stop()
    if shard_writer is not None:
        await shard_writer.stop()
    await reconciler.stop()
    await registry.shutdown()
    log.info("Graceful shutdown завершено: offset генератора збережено, черги — у Redis/на диску")
