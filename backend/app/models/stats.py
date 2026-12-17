from __future__ import annotations

from pydantic import BaseModel


class CacheStats(BaseModel):
    total_queries: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    hit_rate: float = 0.0


class GeneratorStatus(BaseModel):
    running: bool = False
    speed: int = 0  # records per second
    total_loaded: int = 0
    # Розширення (GET /api/generator/status)
    error: str | None = None
    offset: int = 0
    cycle: int = 1
    paused_reason: str | None = None


class SystemStats(BaseModel):
    total_records: int = 0
    mongo_count: int = 0
    elastic_count: int = 0
    neo4j_nodes: dict[str, int] = {}
    cache: CacheStats = CacheStats()
    generator: GeneratorStatus = GeneratorStatus()
