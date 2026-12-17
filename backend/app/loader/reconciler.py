"""Reconciler — фонове "дотягування" ES і Neo4j до стану MongoDB.

Кожні ~2 с для кожної вторинної БД:
  * needs_resync=True (outbox переповнився) і БД здорова → повний resync:
    усі документи з mongo.iter_all() батчами по 500 (ідемпотентно);
  * інакше, якщо outbox не порожній і БД відповідає на ping → забрати до 500
    id, прочитати документи з MongoDB (get_many) і записати; id, яких уже
    немає в MongoDB (епізод видалено), — видалити з цільової БД. Збій →
    id повертаються в outbox, спроба на наступному тіку.

Так після падіння ES/Neo4j і їх повернення дані автоматично стають
консистентними без участі людини (eventual consistency).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app.core.errors import PartialBulkError
from app.core.metrics import metrics
from app.loader.outbox import SECONDARY_DBS

log = logging.getLogger("app.loader.reconciler")

INTERVAL_SEC = 2.0
DRAIN_BATCH = 500
MAX_BATCHES_PER_TICK = 20
WRITE_TIMEOUT_SEC = 30.0
RESYNC_BATCH = 500


async def write_docs(db: str, svc: Any, docs: list[dict[str, Any]]) -> None:
    if db == "elastic":
        await svc.bulk_index_episodes(docs)
    else:
        await svc.bulk_upsert_graph(docs)


class Reconciler:
    def __init__(self, provider: Any, outbox: Any, commands: Any = None, interval: float = INTERVAL_SEC) -> None:
        self._p = provider
        self._outbox = outbox
        self._commands = commands
        self.interval = interval
        self._task: asyncio.Task | None = None
        self._resync_tasks: dict[str, asyncio.Task] = {}
        self.resync_status: dict[str, dict[str, Any]] = {
            db: {"running": False, "done": 0, "total": 0, "error": None, "started_at": None, "finished_at": None}
            for db in SECONDARY_DBS
        }
        self.drained_total: dict[str, int] = {db: 0 for db in SECONDARY_DBS}
        self.last_tick: float | None = None

    # ------------------------------------------------------------------ життєвий цикл

    def start(self) -> None:
        if self.running:
            return
        self._task = asyncio.get_running_loop().create_task(self._loop(), name="reconciler")

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def stop(self) -> None:
        tasks = [t for t in [self._task, *self._resync_tasks.values()] if t is not None and not t.done()]
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def _loop(self) -> None:
        log.info("Reconciler запущено (інтервал %.1f с)", self.interval)
        await self._outbox.load_flags()
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Помилка в циклі reconciler")
            await asyncio.sleep(self.interval)

    # ------------------------------------------------------------------ логіка

    async def _healthy(self, db: str) -> bool:
        svc = await self._p.try_get(db)
        if svc is None:
            return False
        try:
            await asyncio.wait_for(svc.ping(), 2.0)
        except Exception:
            # тримаємо breaker відкритим, поки БД не відповідає на ping —
            # генератор не чекатиме таймаутів, а одразу писатиме id в outbox
            self._outbox.mark_failed(db)
            return False
        if self._outbox.breakers[db].is_open:
            log.info("%s знову доступний — генератор пише напряму", db)
        self._outbox.mark_ok(db)
        return True

    async def tick(self) -> dict[str, int]:
        self.last_tick = time.time()
        drained: dict[str, int] = {}
        for db in SECONDARY_DBS:
            if self.resync_running(db):
                continue
            if self._outbox.needs_resync.get(db):
                if await self._healthy(db):
                    self.start_resync(db)
                continue
            size = await self._outbox.size(db)
            if size == 0:
                if self._outbox.breakers[db].is_open:
                    await self._healthy(db)
                continue
            if not await self._healthy(db):
                continue
            drained[db] = await self.drain(db)
        return drained

    async def drain(self, db: str, max_batches: int = MAX_BATCHES_PER_TICK) -> int:
        total = 0
        for _ in range(max_batches):
            ids = await self._outbox.pop(db, DRAIN_BATCH)
            if not ids:
                break
            ids = list(dict.fromkeys(ids))
            try:
                mongo = await self._p.mongo()
                docs = await asyncio.wait_for(mongo.get_many(ids), WRITE_TIMEOUT_SEC)
            except Exception as e:
                await self._outbox.requeue(db, ids)
                log.warning("Reconciler: MongoDB недоступна (%s) — %d id повернуто в outbox", e.__class__.__name__, len(ids))
                break
            found = {str(d.get("episode_id")) for d in docs}
            missing = [i for i in ids if i not in found]
            t0 = time.perf_counter()
            try:
                svc = await self._p.get(db)
                if docs:
                    await asyncio.wait_for(write_docs(db, svc, docs), WRITE_TIMEOUT_SEC)
                for eid in missing:  # видалені з MongoDB → прибрати і тут
                    await asyncio.wait_for(svc.delete_episode(eid), 5.0)
            except PartialBulkError as e:
                await self._outbox.requeue(db, e.failed_ids)
                total += len(ids) - len(e.failed_ids)
                break
            except Exception as e:
                self._outbox.mark_failed(db)
                await self._outbox.requeue(db, ids)
                log.warning("Reconciler: запис у %s не вдався (%s) — повтор пізніше", db, e.__class__.__name__)
                break
            metrics.record_write(db, len(docs), (time.perf_counter() - t0) * 1000)
            total += len(ids)
        if total:
            self.drained_total[db] += total
            left = await self._outbox.size(db)
            log.info("Reconciler: %s — дозаписано %d записів з outbox (лишилось %d)", db, total, left)
            if self._commands is not None:
                await self._commands.bump_epoch(force=left == 0)
        return total

    # ------------------------------------------------------------------ resync

    def resync_running(self, db: str) -> bool:
        t = self._resync_tasks.get(db)
        return t is not None and not t.done()

    def start_resync(self, db: str) -> bool:
        if db not in SECONDARY_DBS:
            raise ValueError(db)
        if self.resync_running(db):
            return False
        self._resync_tasks[db] = asyncio.get_running_loop().create_task(self._resync(db), name=f"resync-{db}")
        return True

    async def _resync(self, db: str) -> None:
        st = self.resync_status[db]
        st.update(running=True, done=0, total=0, error=None, started_at=time.time(), finished_at=None)
        log.warning("Resync %s: повна синхронізація з MongoDB розпочата", db)
        try:
            # Скидаємо прапорець ДО копіювання: нові збої під час resync знову
            # підуть в outbox (а не будуть відкинуті), тож нічого не загубиться.
            await self._outbox.set_needs_resync(db, False)
            cleared = await self._outbox.clear(db)
            mongo = await self._p.mongo()
            try:
                st["total"] = int(await asyncio.wait_for(mongo.total_count(), 10.0))
            except Exception:
                st["total"] = 0
            svc = await self._p.get(db)
            async for batch in mongo.iter_all(RESYNC_BATCH):
                t0 = time.perf_counter()
                try:
                    await asyncio.wait_for(write_docs(db, svc, batch), WRITE_TIMEOUT_SEC)
                except PartialBulkError as e:
                    await self._outbox.push(db, e.failed_ids)
                metrics.record_write(db, len(batch), (time.perf_counter() - t0) * 1000)
                st["done"] += len(batch)
            log.warning("Resync %s завершено: %d документів (очищено з outbox: %d)", db, st["done"], cleared)
            if self._commands is not None:
                await self._commands.bump_epoch(force=True)
        except asyncio.CancelledError:
            st["error"] = "скасовано"
            await self._outbox.set_needs_resync(db, True)
            raise
        except Exception as e:
            st["error"] = f"{e.__class__.__name__}: {str(e)[:200]}"
            await self._outbox.set_needs_resync(db, True)
            log.error("Resync %s перервано: %s — буде повторено автоматично", db, st["error"])
        finally:
            st["running"] = False
            st["finished_at"] = time.time()
