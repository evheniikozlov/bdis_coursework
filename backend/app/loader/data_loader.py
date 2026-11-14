"""Завантажувач даних з JSONL у всі БД.

Читає корпус епізодів та фанаутить у MongoDB, Elasticsearch, Neo4j.
Швидкість контролюється через Redis (config:generator_speed).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from app.config import settings
from app.services.base import ElasticServiceBase, MongoServiceBase, Neo4jServiceBase, RedisServiceBase

log = logging.getLogger(__name__)

BATCH_SIZE = 100


class DataLoader:

    def __init__(
        self,
        mongo: MongoServiceBase,
        elastic: ElasticServiceBase,
        neo4j: Neo4jServiceBase,
        redis: RedisServiceBase,
    ) -> None:
        self._mongo = mongo
        self._elastic = elastic
        self._neo4j = neo4j
        self._redis = redis
        self._running = False
        self._total_loaded = 0

    def stop(self) -> None:
        self._running = False

    @property
    def total_loaded(self) -> int:
        return self._total_loaded

    async def run(self) -> None:
        self._running = True
        corpus_path = Path(settings.corpus_path)

        if not corpus_path.exists():
            log.error("Corpus file not found: %s", corpus_path)
            return

        log.info("Loading data from %s", corpus_path)
        batch: list[dict] = []

        with open(corpus_path, encoding="utf-8") as f:
            for line in f:
                if not self._running:
                    break

                line = line.strip()
                if not line:
                    continue

                try:
                    episode = json.loads(line)
                except json.JSONDecodeError:
                    continue

                batch.append(episode)

                if len(batch) >= BATCH_SIZE:
                    await self._process_batch(batch)
                    batch = []

                    # Rate limiting
                    speed = await self._redis.get_generator_speed()
                    if speed > 0:
                        delay = BATCH_SIZE / speed
                        await asyncio.sleep(delay)

        # Process remaining
        if batch and self._running:
            await self._process_batch(batch)

        self._running = False
        log.info("Data loading complete. Total: %d", self._total_loaded)

    async def _process_batch(self, batch: list[dict]) -> None:
        start = time.monotonic()

        try:
            await self._mongo.bulk_insert_episodes(batch)
        except Exception:
            log.exception("MongoDB bulk insert failed")

        try:
            await self._elastic.bulk_index_episodes(batch)
        except Exception:
            log.exception("Elasticsearch bulk index failed")

        try:
            await self._neo4j.bulk_upsert_graph(batch)
        except Exception:
            log.exception("Neo4j bulk upsert failed")

        self._total_loaded += len(batch)
        elapsed = time.monotonic() - start

        await self._redis.incr_stat("total_records", len(batch))

        if self._total_loaded % 1000 == 0:
            log.info(
                "Loaded %d records (batch %.1fms)",
                self._total_loaded,
                elapsed * 1000,
            )
