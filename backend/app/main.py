"""FastAPI application — точка входу бекенду."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.dependencies import shutdown_services
from app.routers import episodes, generator, graph, people, search, stats


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s  %(levelname)-5s  [%(name)s]  %(message)s",
        datefmt="%H:%M:%S",
    )
    log = logging.getLogger(__name__)
    log.info("Starting BDIS Podcasts API (stubs=%s)", settings.use_stubs)
    yield
    # Shutdown
    await shutdown_services()
    log.info("BDIS Podcasts API stopped")


app = FastAPI(
    title="BDIS Podcasts API",
    description="Розподілена система збору та пошуку подкастів",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routers
app.include_router(episodes.router)
app.include_router(search.router)
app.include_router(graph.router)
app.include_router(people.router)
app.include_router(stats.router)
app.include_router(generator.router)


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "stubs": settings.use_stubs,
    }
