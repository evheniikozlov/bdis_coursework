"""Завантажувач даних з JSONL у всі БД.

Читає корпус епізодів та фанаутить у MongoDB, Elasticsearch, Neo4j.
Швидкість контролюється через Redis (config:generator_speed).
Батч фіксованого розміру — всі три БД отримують дані паралельно.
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

MAX_BATCH_SIZE = 100
DB_TIMEOUT = 30  # секунд на одну операцію з БД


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
        buffer: list[dict] = []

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

                buffer.append(episode)

                speed = await self._redis.get_generator_speed()
                batch_size = min(max(1, speed), MAX_BATCH_SIZE)

                if len(buffer) >= batch_size:
                    await self._process_batch(buffer, speed)
                    buffer = []

        # Process remaining
        if buffer and self._running:
            speed = await self._redis.get_generator_speed()
            await self._process_batch(buffer, speed)

        self._running = False

        # Увімкнути refresh та зробити дані доступними для пошуку
        try:
            es_client = self._elastic.client  # type: ignore[attr-defined]
            await es_client.indices.put_settings(
                index=self._elastic.index,  # type: ignore[attr-defined]
                settings={"refresh_interval": "1s"},
            )
            await es_client.indices.refresh(index=self._elastic.index)  # type: ignore[attr-defined]
            log.info("Elasticsearch refresh enabled and index refreshed")
        except Exception:
            log.warning("Could not refresh Elasticsearch index")

        log.info("Data loading complete. Total: %d", self._total_loaded)

    async def _process_batch(self, batch: list[dict], target_speed: int) -> None:
        start = time.monotonic()

        # Всі три БД отримують батч паралельно, з таймаутом
        await asyncio.gather(
            self._safe_call("MongoDB", self._mongo.bulk_insert_episodes, batch),
            self._safe_call("Elasticsearch", self._elastic.bulk_index_episodes, batch),
            self._safe_call("Neo4j", self._neo4j.bulk_upsert_graph, batch),
        )

        self._total_loaded += len(batch)
        elapsed = time.monotonic() - start

        await self._redis.incr_stat("total_records", len(batch))

        if self._total_loaded % 1000 == 0:
            log.info(
                "Loaded %d records (batch %.1fms)",
                self._total_loaded,
                elapsed * 1000,
            )

        # Rate limiting: затримка щоб не перевищити target_speed
        if target_speed > 0:
            expected = len(batch) / target_speed
            remaining = expected - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)

    @staticmethod
    async def _safe_call(name: str, fn, batch: list[dict]) -> None:
        try:
            await asyncio.wait_for(fn(batch), timeout=DB_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning("%s timed out (%ds), skipping batch", name, DB_TIMEOUT)
        except Exception:
            log.exception("%s bulk operation failed, skipping batch", name)
