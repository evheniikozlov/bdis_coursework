"""FastAPI application — точка входу бекенду.

Шари (Layered + Hexagonal + CQRS):
  routers/      — контролери (HTTP, валідація, коди відповідей) — тонкі
  application/  — сценарії використання: commands (запис) / queries (читання)
  services/     — адаптери до БД (реалізують порти з services/base.py)
  models/       — DTO (Pydantic)
  core/         — наскрізне: логування, метрики, класифікація помилок, нормалізація
  loader/       — генератор (запис), outbox + reconciler, тіньовий читач (фонове читання)

Потік запиту: controller → application (Queries/Commands) → port (ABC) → adapter → БД.
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.core.errors import ALL_DB_ERRORS, classify_unavailable
from app.core.logging_config import setup_logging
from app.core.metrics import metrics

# Логування налаштовуємо якомога раніше (ще до створення сервісів)
setup_logging()

from app.dependencies import shutdown_services, start_background  # noqa: E402
from app.routers import (  # noqa: E402
    admin,
    analytics,
    cluster,
    episodes,
    generator,
    graph,
    logs,
    metrics as metrics_router,
    people,
    search,
    shadow,
    stats,
)

log = logging.getLogger("app.main")
req_log = logging.getLogger("app.request")

SLOW_REQUEST_MS = 1000.0
_NOT_MEASURED = ("/api/metrics", "/api/logs/stream")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    log.info("Старт BDIS Podcasts API (stubs=%s)", settings.use_stubs)
    # Не чекаємо БД: сервіси ініціалізуються у фоні та ліниво (застосунок
    # стартує навіть якщо всі БД лежать)
    await start_background()
    yield
    await shutdown_services()
    log.info("BDIS Podcasts API зупинено")


app = FastAPI(
    title="BDIS Podcasts API",
    description="Розподілена система збору, пошуку та моніторингу подкастів",
    version="1.0.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Помилки: недоступна БД → 503 {"detail", "component"} (ніколи не 500)
# ---------------------------------------------------------------------------


def _unavailable_response(exc: BaseException, component: str) -> JSONResponse:
    detail = getattr(exc, "detail", None) or f"{component} недоступний: {exc.__class__.__name__}"
    return JSONResponse(status_code=503, content={"detail": str(detail)[:300], "component": component})


async def _db_error_handler(request: Request, exc: Exception) -> JSONResponse:
    component = classify_unavailable(exc) or "unknown"
    log.warning("503 %s %s: %s недоступний (%s)", request.method, request.url.path, component, exc.__class__.__name__)
    return _unavailable_response(exc, component)


for _exc_cls in ALL_DB_ERRORS:
    app.add_exception_handler(_exc_cls, _db_error_handler)

try:
    from pymongo.errors import DuplicateKeyError

    async def _duplicate_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "Документ з таким id вже існує"})

    app.add_exception_handler(DuplicateKeyError, _duplicate_handler)
except ImportError:  # pragma: no cover
    pass


class ObservabilityMiddleware:
    """Чистий ASGI middleware (не буферизує SSE):
    * X-Response-Time: <ms> у кожній відповіді;
    * метрика латентності /api/* (крім /api/metrics*, /api/logs/stream);
    * останній рубіж обробки помилок: недоступна БД → 503, інше → 500 JSON + ERROR-лог.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        t0 = time.perf_counter()
        path: str = scope.get("path", "")
        status_holder = {"status": 500, "started": False}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["started"] = True
                ms = (time.perf_counter() - t0) * 1000
                headers = list(message.get("headers", []))
                headers.append((b"x-response-time", f"{ms:.2f}".encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            if status_holder["started"]:
                raise
            component = classify_unavailable(exc)
            if component is not None:
                log.warning("503 %s %s: %s недоступний (%s)", scope.get("method"), path, component, exc.__class__.__name__)
                response = _unavailable_response(exc, component)
            else:
                log.exception("500 %s %s: необроблена помилка", scope.get("method"), path)
                response = JSONResponse(status_code=500, content={"detail": f"Внутрішня помилка: {exc.__class__.__name__}"})
            await response(scope, receive, send_wrapper)
        finally:
            ms = (time.perf_counter() - t0) * 1000
            if path.startswith("/api/") and not path.startswith(_NOT_MEASURED):
                metrics.record_api(ms, status_holder["status"])
                if ms > SLOW_REQUEST_MS:
                    req_log.warning("Повільний запит %s %s → %s за %.0f мс",
                                    scope.get("method"), path, status_holder["status"], ms)
                elif req_log.isEnabledFor(logging.DEBUG):
                    req_log.debug("%s %s → %s %.1fms", scope.get("method"), path, status_holder["status"], ms)


# Порядок: Observability всередині CORS — відповіді 503/500 теж отримують CORS-заголовки
app.add_middleware(ObservabilityMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Response-Time"],
)

# Routers
for _r in (episodes, search, graph, people, stats, generator, cluster, analytics,
           metrics_router, logs, admin, shadow):
    app.include_router(_r.router)


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "stubs": settings.use_stubs,
    }
