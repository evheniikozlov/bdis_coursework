"""CQRS — сторона запису (Commands).

Порядок запису для кожної команди:
  1. MongoDB (джерело правди). Помилка тут = помилка команди (503 / повтор у генераторі).
  2. Elasticsearch і Neo4j — ПАРАЛЕЛЬНО. Помилка/таймаут вторинної БД НЕ
     ламає команду: id епізоду кладеться в outbox, reconciler дозапише
     пізніше з MongoDB (eventual consistency між сховищами — AP-вибір для
     пошуку/графа при CP-записі в MongoDB з write concern majority).
  3. Інвалідація кешу пошуку — інкремент епохи (для генератора — не частіше
     ніж раз на settings.cache_epoch_interval_sec).

Update/Delete теж поширюються в ES і Neo4j (раніше змінювалась лише MongoDB —
пошук і граф показували застарілі/видалені епізоди).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app.config import settings
from app.core.errors import PartialBulkError
from app.core.metrics import metrics
from app.models.episode import Episode, EpisodeCreate

log = logging.getLogger("app.application.commands")

SECONDARY_TIMEOUT_SEC = 15.0
CRUD_SECONDARY_TIMEOUT_SEC = 5.0
IMMUTABLE_FIELDS = {"_id", "episode_id"}


class Commands:
    def __init__(self, provider: Any, outbox: Any) -> None:
        self._p = provider
        self.outbox = outbox
        self._last_bump = 0.0
        self._pending_bump = False
        # ShardedWriter (loader/shard_writer.py) — встановлюється в dependencies для реального кластера
        self.writer: Any = None

    # ------------------------------------------------------------- cache epoch

    async def bump_epoch(self, force: bool = False) -> int | None:
        """INCR cache:epoch. Без force — не частіше ніж cache_epoch_interval_sec."""
        now = time.monotonic()
        if not force and now - self._last_bump < settings.cache_epoch_interval_sec:
            self._pending_bump = True
            return None
        redis = await self._p.try_get("redis")
        if redis is None:
            self._pending_bump = True
            return None
        try:
            epoch = await asyncio.wait_for(redis.bump_epoch(), 1.0)
        except Exception as e:
            self._pending_bump = True
            log.debug("bump_epoch пропущено: Redis недоступний (%s)", e.__class__.__name__)
            return None
        self._last_bump = now
        self._pending_bump = False
        log.debug("Кеш інвалідовано: епоха %d", epoch)
        return epoch

    async def flush_epoch(self) -> None:
        """Якщо були записи після останнього bump — зробити bump зараз (стоп генератора)."""
        if self._pending_bump:
            await self.bump_epoch(force=True)

    # ------------------------------------------------------------ secondaries

    async def _write_secondary(self, db: str, docs: list[dict[str, Any]], *, replace: bool = False,
                               timeout: float = SECONDARY_TIMEOUT_SEC) -> str:
        """Записати docs в одну вторинну БД. Повертає "ok" | "deferred" | "failed"."""
        ids = [str(d["episode_id"]) for d in docs]
        if not self.outbox.available(db):
            await self.outbox.push(db, ids)
            return "deferred"
        t0 = time.perf_counter()
        try:
            svc = await self._p.get(db)
            if db == "elastic":
                coro = svc.bulk_index_episodes(docs)
            elif replace:
                coro = self._neo4j_replace(svc, docs)
            else:
                coro = svc.bulk_upsert_graph(docs)
            await asyncio.wait_for(coro, timeout)
        except PartialBulkError as e:
            ms = (time.perf_counter() - t0) * 1000
            ok_n = len(ids) - len(e.failed_ids)
            metrics.record_write(db, ok_n, ms)
            metrics.record_write_error(db)
            await self.outbox.push(db, e.failed_ids)
            log.warning("%s: %d з %d документів відкладено в outbox", db, len(e.failed_ids), len(ids))
            return "failed"
        except Exception as e:
            self.outbox.mark_failed(db)
            metrics.record_write_error(db)
            await self.outbox.push(db, ids)
            log.warning("Запис у %s не вдався (%s: %s) — %d id відкладено в outbox",
                        db, e.__class__.__name__, str(e)[:120], len(ids))
            return "failed"
        metrics.record_write(db, len(ids), (time.perf_counter() - t0) * 1000)
        self.outbox.mark_ok(db)
        return "ok"

    @staticmethod
    async def _neo4j_replace(svc: Any, docs: list[dict[str, Any]]) -> None:
        # Оновлення могло прибрати гостя — MERGE лишив би старий зв'язок,
        # тому спершу DETACH DELETE епізоду, потім створюємо заново.
        for d in docs:
            await svc.delete_episode(str(d["episode_id"]))
        await svc.bulk_upsert_graph(docs)

    async def _delete_secondary(self, db: str, episode_id: str) -> str:
        if not self.outbox.available(db):
            await self.outbox.push(db, [episode_id])  # reconciler: немає в Mongo → видалить
            return "deferred"
        try:
            svc = await self._p.get(db)
            await asyncio.wait_for(svc.delete_episode(episode_id), CRUD_SECONDARY_TIMEOUT_SEC)
        except Exception as e:
            self.outbox.mark_failed(db)
            await self.outbox.push(db, [episode_id])
            log.warning("Видалення з %s не вдалось (%s) — id у outbox", db, e.__class__.__name__)
            return "failed"
        return "ok"

    async def fanout(self, docs: list[dict[str, Any]], *, replace: bool = False,
                     timeout: float = SECONDARY_TIMEOUT_SEC) -> dict[str, str]:
        """Паралельний запис у ES і Neo4j (з outbox при збої)."""
        if not docs:
            return {"elastic": "ok", "neo4j": "ok"}
        es, neo = await asyncio.gather(
            self._write_secondary("elastic", docs, replace=replace, timeout=timeout),
            self._write_secondary("neo4j", docs, replace=replace, timeout=timeout),
        )
        return {"elastic": es, "neo4j": neo}

    # --------------------------------------------------------------- CRUD

    async def create_episode(self, episode: EpisodeCreate) -> Episode:
        mongo = await self._p.mongo()
        t0 = time.perf_counter()
        result = await mongo.create_episode(episode)
        metrics.record_write("mongo", 1, (time.perf_counter() - t0) * 1000)
        res = await self.fanout([episode.model_dump()], timeout=CRUD_SECONDARY_TIMEOUT_SEC)
        await self.bump_epoch(force=True)
        log.info("Створено епізод %s (elastic=%s, neo4j=%s)", episode.episode_id, res["elastic"], res["neo4j"])
        return result

    async def update_episode(self, episode_id: str, updates: dict[str, Any]) -> Episode | None:
        updates = {k: v for k, v in updates.items() if k not in IMMUTABLE_FIELDS}
        mongo = await self._p.mongo()
        updated = await mongo.update_episode(episode_id, updates)
        if updated is None:
            return None
        # Повний документ (з transcript) — для переіндексації
        try:
            docs = await mongo.get_many([episode_id])
        except Exception:
            docs = []
        doc = docs[0] if docs else updated.model_dump()
        res = await self.fanout([doc], replace=True, timeout=CRUD_SECONDARY_TIMEOUT_SEC)
        await self.bump_epoch(force=True)
        log.info("Оновлено епізод %s поля=%s (elastic=%s, neo4j=%s)",
                 episode_id, sorted(updates), res["elastic"], res["neo4j"])
        return updated

    async def delete_episode(self, episode_id: str) -> bool:
        mongo = await self._p.mongo()
        if not await mongo.delete_episode(episode_id):
            return False
        es, neo = await asyncio.gather(
            self._delete_secondary("elastic", episode_id),
            self._delete_secondary("neo4j", episode_id),
        )
        await self.bump_epoch(force=True)
        log.info("Видалено епізод %s (elastic=%s, neo4j=%s)", episode_id, es, neo)
        return True

    # -------------------------------------------------------- IngestBatch

    async def ingest_primary(self, batch: list[dict[str, Any]]) -> int:
        """Крок 1 IngestBatch: bulk insert у MongoDB (кидає виняток — повторює генератор).

        Передаємо копії словників: insert_many додає в документ `_id` (ObjectId).
        Дублікати episode_id MongoService ігнорує (ідемпотентний повтор батчу).
        """
        mongo = await self._p.mongo()
        t0 = time.perf_counter()
        try:
            inserted = await mongo.bulk_insert_episodes([dict(d) for d in batch])
        except Exception:
            metrics.record_write_error("mongo")
            raise
        ms = (time.perf_counter() - t0) * 1000
        metrics.record_write("mongo", len(batch), ms)
        log.debug("mongo.bulk_insert %.1fms batch=%d inserted=%s", ms, len(batch), inserted)
        return inserted

    async def ingest_secondary(self, batch: list[dict[str, Any]]) -> dict[str, str]:
        """Крок 2 IngestBatch: ES ‖ Neo4j (outbox при збої) + rate-limited bump епохи."""
        res = await self.fanout(batch)
        await self.bump_epoch()
        return res
