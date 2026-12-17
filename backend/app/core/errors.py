"""Класифікація помилок доступності БД та простий circuit breaker.

Ідея: будь-яка помилка "БД недоступна" (мережа, вибір сервера, перевибори
PRIMARY, обрив сесії) має перетворюватися на HTTP 503 з полем `component`,
а не на 500. Шар застосунку також використовує класифікацію, щоб вирішити,
чи можна деградувати (Redis → без кешу, ES → пошук у MongoDB).
"""

from __future__ import annotations

import asyncio
import errno
import time


class ComponentUnavailable(Exception):
    """Компонент (mongo|elastic|neo4j|redis) недоступний — відповідь 503."""

    def __init__(self, component: str, detail: str = "") -> None:
        self.component = component
        self.detail = detail or f"{component} недоступний"
        super().__init__(self.detail)


class PartialBulkError(Exception):
    """Частина документів у bulk-запиті не записалась (ids — що повторити)."""

    def __init__(self, failed_ids: list[str], detail: str = "") -> None:
        self.failed_ids = failed_ids
        super().__init__(detail or f"{len(failed_ids)} документів не записано")


def _mongo_errors() -> tuple[type[BaseException], ...]:
    try:
        from pymongo import errors as e

        return (
            e.ServerSelectionTimeoutError,
            e.AutoReconnect,  # включає NotPrimaryError, NetworkTimeout
            e.ConnectionFailure,
            e.NotPrimaryError,
            e.ExecutionTimeout,
            e.WTimeoutError,
        )
    except Exception:  # pragma: no cover
        return ()


def _elastic_errors() -> tuple[type[BaseException], ...]:
    try:
        import elastic_transport as et
        import elasticsearch as es

        return (es.ConnectionError, es.ConnectionTimeout, et.ConnectionError, et.TransportError)
    except Exception:  # pragma: no cover
        return ()


def _neo4j_errors() -> tuple[type[BaseException], ...]:
    try:
        from neo4j import exceptions as e

        # TransientError (напр. MemoryPoolOutOfMemoryError під піковим навантаженням) — Neo4j тимчасово
        # не може обслужити запит: для клієнта це 503 «спробуйте пізніше», а не 500 «помилка в коді».
        return (e.ServiceUnavailable, e.SessionExpired, e.TransientError)
    except Exception:  # pragma: no cover
        return ()


def _redis_errors() -> tuple[type[BaseException], ...]:
    try:
        from redis import exceptions as e

        return (e.ConnectionError, e.TimeoutError, e.BusyLoadingError)
    except Exception:  # pragma: no cover
        return ()


MONGO_ERRORS = _mongo_errors()
ELASTIC_ERRORS = _elastic_errors()
NEO4J_ERRORS = _neo4j_errors()
REDIS_ERRORS = _redis_errors()

ALL_DB_ERRORS: tuple[type[BaseException], ...] = (
    ComponentUnavailable,
    *MONGO_ERRORS,
    *ELASTIC_ERRORS,
    *NEO4J_ERRORS,
    *REDIS_ERRORS,
)

_CONN_ERRNOS = {errno.ECONNREFUSED, errno.ECONNRESET, errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ETIMEDOUT}


def classify_unavailable(exc: BaseException, default: str | None = None) -> str | None:
    """Повертає назву компонента, якщо exc означає "БД недоступна", інакше None.

    default — компонент, до якого відноситься виклик (якщо помилка загальна,
    напр. OSError/таймаут, а ми знаємо, яку БД викликали).
    """
    if isinstance(exc, ComponentUnavailable):
        return exc.component
    comp = getattr(exc, "component", None)  # стаби кидають помилки з атрибутом component
    if isinstance(comp, str):
        return comp
    if MONGO_ERRORS and isinstance(exc, MONGO_ERRORS):
        return "mongo"
    if ELASTIC_ERRORS and isinstance(exc, ELASTIC_ERRORS):
        # ApiError (4xx/5xx від живого ES) — не помилка доступності, але
        # TransportError у elastic_transport — це саме мережевий рівень.
        return "elastic"
    if NEO4J_ERRORS and isinstance(exc, NEO4J_ERRORS):
        return "neo4j"
    if REDIS_ERRORS and isinstance(exc, REDIS_ERRORS):
        return "redis"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return default or "unknown"
    if isinstance(exc, ConnectionError):
        return default or "unknown"
    if isinstance(exc, OSError) and exc.errno in _CONN_ERRNOS:
        return default or "unknown"
    return None


class CircuitBreaker:
    """Мінімальний circuit breaker: після помилки компонент вважається
    недоступним `cooldown` секунд (запити одразу йдуть у fallback / outbox),
    потім один "пробний" виклик (half-open). Не потокобезпечний — лише для
    одного event loop."""

    def __init__(self, name: str, cooldown: float = 2.0, max_cooldown: float = 10.0) -> None:
        self.name = name
        self.base_cooldown = cooldown
        self.max_cooldown = max_cooldown
        self._cooldown = cooldown
        self._open_until = 0.0
        self.failures = 0

    @property
    def is_open(self) -> bool:
        return time.monotonic() < self._open_until

    def allow(self) -> bool:
        return not self.is_open

    def record_failure(self) -> None:
        self.failures += 1
        self._open_until = time.monotonic() + self._cooldown
        self._cooldown = min(self._cooldown * 2, self.max_cooldown)

    def record_success(self) -> None:
        if self.failures:
            self.failures = 0
        self._cooldown = self.base_cooldown
        self._open_until = 0.0
