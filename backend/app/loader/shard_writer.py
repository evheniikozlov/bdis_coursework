"""Запис у MongoDB з чергою на КОЖНУ шарду (Sharded write-behind queue).

Проблема, яку розв'язує модуль. mongos приймає батч цілком: якщо одна шарда
недоступна (немає PRIMARY, мережевий розрив), insert_many чекає на неї до
таймауту, і раніше генератор повторював УВЕСЬ батч, а потім зупинявся — дві
живі шарди простоювали разом із мертвою.

Тепер:
  1. ShardMap (core/shard_map.py) знає, на яку шарду піде кожен документ
     (той самий хеш, що й у MongoDB, + діапазони чанків з config.chunks).
  2. ShardHealth стежить за кожною шардою через heartbeat-моніторинг драйвера
     (окремий клієнт на кожен replica set): PRIMARY є → "up", лише SECONDARY →
     "readonly", ніхто не відповідає → "down". Реакція ~1–2 с.
  3. Батч генератора розкладається по шардах; група живої шарди пишеться
     напряму (паралельно з іншими, таймаут операції 5 с), група недоступної —
     одразу в її чергу. Тож дві живі шарди пишуть з тією ж швидкістю.
  4. Черга шарди: Redis list `mongoq:{shard}` (переживає рестарт бекенду);
     якщо Redis теж лежить — обмежена черга в пам'яті процесу (при graceful
     shutdown вивантажується на диск).
  5. Дозапис (drainer): коли шарда знову "up", черга дозаписується на неї
     порціями (FIFO: поки черга не порожня, нові документи шарди теж ідуть у
     хвіст), після запису в MongoDB — fanout в Elasticsearch/Neo4j.
  6. Переповнення (черга ≥ ліміту): сповіщення адміністратору (ERROR у лозі,
     банер в UI) і backpressure — генератор стає на паузу, доки адміністратор
     не обере дію:
       * clear        — очистити чергу (дані черги втрачаються, свідомо);
       * disk         — вивантажити чергу на диск (spool-файл) і далі писати туди;
       * redistribute — писати документи шарди на ДВІ ІНШІ (живі) шарди: у бази
                        {db}_spill_{shard}, чия PRIMARY-шарда жива; документи
                        одразу доступні для пошуку, а коли шарда повернеться —
                        переносяться на неї.

Усі записи ідемпотентні (унікальний індекс {show_id, episode_id}), тому
повтор/дубль при дозаписі безпечний.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.config import settings
from app.core.errors import CircuitBreaker
from app.core.metrics import metrics
from app.core.shard_map import ShardMap

log = logging.getLogger("app.loader.shard_writer")

QUEUE_KEY = "mongoq:{}"
# Черга ДОСТУПНОЇ шарди понад цю частку ліміту → пауза генератора (повільна шарда, а не впала)
SLOW_SHARD_FRACTION = 0.5
MODES_KEY = "mongoq:modes"
CHUNKMAP_KEY = "mongoq:chunkmap"
LIMIT_KEY = "mongoq:limit"

MODE_QUEUE = "queue"
MODE_DISK = "disk"
MODE_REDISTRIBUTE = "redistribute"
ACTIONS = ("clear", "disk", "redistribute")

REDIS_OP_TIMEOUT = 1.5
MAP_REFRESH_SEC = 30.0
MAP_RETRY_SEC = 5.0
SHOWS_REFRESH_SEC = 60.0
SIZES_REFRESH_SEC = 2.0
TICK_SEC = 0.25
DRAIN_CHUNKS_PER_TICK = 4
HEALTH_GRACE_SEC = 3.0  # перші секунди після старту моніторів стан "unknown" вважаємо "up"


# ---------------------------------------------------------------------------
# Стан шард (heartbeat-моніторинг драйвера)
# ---------------------------------------------------------------------------


class ShardHealth:
    """Доступність кожної шарди за даними моніторингу pymongo (без запитів у event loop).

    На кожну шарду — синхронний MongoClient на її replica set з heartbeatFrequencyMS=1000
    і connectTimeoutMS=1000: фонові потоки драйвера пінгують членів, а ми лише читаємо
    topology_description (миттєво). Шарда, чиї процеси "зависли" (SIGSTOP) або впали,
    стає недоступною за 1–2 с.
    """

    def __init__(self, replica_sets: dict[str, list[str]]) -> None:
        self._rs = {k: v for k, v in replica_sets.items() if k != "configRS"}
        self._clients: dict[str, Any] = {}
        self._started = 0.0

    def start(self) -> None:
        if self._clients or not self._rs:
            return
        from pymongo import MongoClient

        for rs, hosts in self._rs.items():
            self._clients[rs] = MongoClient(
                hosts, replicaSet=rs, heartbeatFrequencyMS=1000, connectTimeoutMS=1000,
                serverSelectionTimeoutMS=500, socketTimeoutMS=1000, maxPoolSize=1,
            )
        self._started = time.monotonic()

    def close(self) -> None:
        for c in self._clients.values():
            try:
                c.close()
            except Exception:
                pass
        self._clients.clear()

    def state(self, shard: str) -> str:
        c = self._clients.get(shard)
        if c is None:
            return "unknown"
        from pymongo import ReadPreference

        td = c.topology_description
        if td.has_writable_server():
            return "up"
        if td.has_readable_server(ReadPreference.NEAREST):
            return "readonly"
        if time.monotonic() - self._started < HEALTH_GRACE_SEC:
            return "unknown"
        return "down"

    def writable(self, shard: str) -> bool:
        return self.state(shard) in ("up", "unknown")

    def readable(self, shard: str) -> bool:
        return self.state(shard) in ("up", "readonly", "unknown")


# ---------------------------------------------------------------------------
# Черга однієї шарди
# ---------------------------------------------------------------------------


class _Shard:
    def __init__(self, name: str) -> None:
        self.name = name
        self.breaker = CircuitBreaker(f"mongo:{name}", cooldown=1.0, max_cooldown=5.0)
        self.mode = MODE_QUEUE
        self.mem: deque[str] = deque()
        self.redis_n = 0
        self.disk_n = 0
        self.disk_pos = 0
        self.spill_n = 0
        self.overflow = False
        self.overflow_since: float | None = None
        self.queued_total = 0
        self.drained_total = 0
        self.dropped_total = 0
        self.redistributed_total = 0
        self.last_error: str | None = None
        self.lock = asyncio.Lock()

    @property
    def backlog(self) -> int:
        return len(self.mem) + self.redis_n + self.disk_n + self.spill_n

    @property
    def queue_n(self) -> int:
        """Документи, що ще НЕ в MongoDB (redis + пам'ять + диск)."""
        return len(self.mem) + self.redis_n + self.disk_n


def _dumps(d: dict[str, Any]) -> str:
    return json.dumps(d, ensure_ascii=False, default=str)


class ShardedWriter:
    def __init__(self, provider: Any, fanout: Callable[[list[dict[str, Any]]], Awaitable[Any]],
                 health: ShardHealth | None = None, spool_dir: str | Path | None = None) -> None:
        self._p = provider
        self._fanout = fanout
        self.health = health
        self.map = ShardMap()
        self.max_queue = settings.mongo_queue_max
        self.spool_dir = Path(spool_dir or settings.spool_dir)
        self._shards: dict[str, _Shard] = {}
        self._task: asyncio.Task | None = None
        self._running = False
        self._next_map_try = 0.0
        self._next_shows = 0.0
        self._next_sizes = 0.0
        self._restored = False
        self._spill_ready = False
        self._bg: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ helpers

    def shard(self, name: str) -> _Shard:
        st = self._shards.get(name)
        if st is None:
            st = self._shards[name] = _Shard(name)
        return st

    async def _redis(self) -> Any | None:
        try:
            return await self._p.redis()
        except Exception:
            return None

    async def _mongo(self) -> Any | None:
        try:
            m = await self._p.mongo()
        except Exception:
            return None
        if not getattr(m, "supports_routing", False):
            return None
        # фільтр живих шард для читань (сервіс міг бути перестворений після збою)
        if m.read_guard is not self.read_filter:
            m.read_guard = self.read_filter
            m.unavailable_shards = self.unreadable_shards
        return m

    def _writable(self, name: str) -> bool:
        return self.health.writable(name) if self.health else True

    def _readable(self, name: str) -> bool:
        return self.health.readable(name) if self.health else True

    def state(self, name: str) -> str:
        return self.health.state(name) if self.health else "unknown"

    # --------------------------------------------------- читання без мертвих шард

    def unreadable_shards(self) -> list[str]:
        return [s for s in self.map.shards if not self._readable(s)]

    def read_filter(self) -> dict[str, Any] | None:
        if not self.map.loaded:
            return None
        down = self.unreadable_shards()
        if not down:
            return None
        live = set(self.map.shards) - set(down)
        return {"show_id": {"$in": self.map.shows_on(live)}}

    # ------------------------------------------------------------- карта шард

    async def ensure_ready(self) -> bool:
        if self.map.loaded:
            return True
        now = time.monotonic()
        if now < self._next_map_try:
            return False
        self._next_map_try = now + MAP_RETRY_SEC
        await self._load_map()
        return self.map.loaded

    async def _load_map(self) -> None:
        mongo = await self._mongo()
        redis = await self._redis()
        if mongo is not None:
            try:
                chunks, shards = await asyncio.wait_for(mongo.load_chunk_map(), 5.0)
                if chunks:
                    self.map.load(chunks, shards, time.monotonic())
                    if redis is not None:
                        try:
                            await asyncio.wait_for(redis.set_json(CHUNKMAP_KEY, self.map.to_json()), REDIS_OP_TIMEOUT)
                        except Exception:
                            pass
                    for s in self.map.shards:
                        self.shard(s)
                    return
            except Exception as e:
                log.warning("Карта шард: config.chunks недоступні (%s)", e.__class__.__name__)
        if not self.map.loaded and redis is not None:
            # MongoDB недоступна вже на старті — беремо збережену карту з Redis
            try:
                data = await asyncio.wait_for(redis.get_json(CHUNKMAP_KEY), REDIS_OP_TIMEOUT)
                if data:
                    self.map.load_json(data, time.monotonic())
                    for s in self.map.shards:
                        self.shard(s)
                    log.warning("Карта шард узята з Redis (MongoDB недоступна)")
            except Exception:
                pass

    async def _refresh_shows(self) -> None:
        mongo = await self._mongo()
        if mongo is None:
            return
        try:
            self.map.remember_shows(await asyncio.wait_for(mongo.distinct_shows(), 6.0))
        except Exception:
            pass

    # -------------------------------------------------------------- запис

    async def write(self, batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Записати батч. Повертає документи, що вже в MongoDB (для fanout у ES/Neo4j);
        решта — у черзі своєї шарди."""
        groups = self.map.group(batch)
        results = await asyncio.gather(*(self._write_group(sh, docs) for sh, docs in groups.items()))
        return [d for r in results for d in r]

    async def _write_group(self, name: str, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        st = self.shard(name)
        if st.backlog > 0 or not st.breaker.allow() or not self._writable(name):
            return await self._divert(st, docs)
        mongo = await self._mongo()
        if mongo is None:
            return await self._divert(st, docs)
        t0 = time.perf_counter()
        try:
            await mongo.insert_routed(docs)
        except Exception as e:
            st.breaker.record_failure()
            st.last_error = f"{e.__class__.__name__}: {str(e)[:160]}"
            metrics.record_write_error("mongo")
            log.warning("Шарда %s не прийняла %d документів (%s) — у чергу шарди", name, len(docs), st.last_error)
            return await self._divert(st, docs)
        ms = (time.perf_counter() - t0) * 1000
        st.breaker.record_success()
        metrics.record_write("mongo", len(docs), ms)
        metrics.record_write(f"shard:{name}", len(docs), ms)
        return docs

    async def _divert(self, st: _Shard, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Документи недоступної шарди → spill / диск / черга (залежно від режиму)."""
        if st.mode == MODE_REDISTRIBUTE and await self._spill(st, docs):
            return docs  # уже в MongoDB (на живих шардах) → можна індексувати
        if st.mode == MODE_DISK:
            if await self._disk_append(st, [_dumps(d) for d in docs]):
                self._after_enqueue(st, len(docs))
                return []
        await self._queue_push(st, [_dumps(d) for d in docs])
        self._after_enqueue(st, len(docs))
        return []

    def _after_enqueue(self, st: _Shard, n: int) -> None:
        st.queued_total += n
        metrics.record_write(f"queued:{st.name}", n, 0.0)
        full = st.queue_n >= self.max_queue if st.mode == MODE_QUEUE else (
            st.mode == MODE_DISK and self._disk_free_gb() < settings.spool_min_free_gb)
        if full and not st.overflow:
            st.overflow = True
            st.overflow_since = time.time()
            log.error(
                "СПОВІЩЕННЯ АДМІНІСТРАТОРУ: черга шарди %s переповнена (%d ≥ %d, режим %s). Генератор "
                "призупинено (backpressure). Оберіть дію: очистити чергу / вивантажити на диск / "
                "перерозподілити на інші шарди (UI → Кластер або POST /api/admin/mongo-queue/%s/<action>)",
                st.name, st.queue_n, self.max_queue, st.mode, st.name)

    def blocked(self) -> str | None:
        """Причина паузи генератора (backpressure) або None.

        1) Черга переповнена — пауза до рішення адміністратора.
        2) Шарда ДОСТУПНА, але її черга велика (> половини ліміту): шарда жива, проте повільна
           (перевантажений диск, таймаути запису) і не встигає дозаписати чергу, поки генератор додає
           нові документи в її хвіст (FIFO). Черга — для недоступних шард; повільну шарду правильно
           не завалювати, а пригальмувати генератор, доки вона не дозапише чергу. Інакше черга
           доростає до ліміту і адміністратор отримує сповіщення, хоча шарда не впала.
        """
        for st in self._shards.values():
            if st.overflow:
                return (f"Черга шарди {st.name} переповнена ({st.queue_n} ≥ {self.max_queue}) — "
                        f"очікую рішення адміністратора")
        for st in self._shards.values():
            if st.mode == MODE_QUEUE and st.queue_n > self.max_queue * SLOW_SHARD_FRACTION \
                    and self.state(st.name) == "up":
                return (f"Шарда {st.name} доступна, але не встигає дозаписати чергу ({st.queue_n} док.) — "
                        f"пауза генератора до дозапису")
        return None

    # -------------------------------------------------------- сховища черги

    async def _queue_push(self, st: _Shard, items: list[str]) -> None:
        redis = await self._redis()
        if redis is not None and not st.mem:
            try:
                st.redis_n = await asyncio.wait_for(redis.queue_push(QUEUE_KEY.format(st.name), items),
                                                    REDIS_OP_TIMEOUT)
                return
            except Exception as e:
                log.warning("Черга %s: Redis недоступний (%s) — %d документів у пам'ять процесу",
                            st.name, e.__class__.__name__, len(items))
        st.mem.extend(items)

    def _spool_path(self, name: str) -> Path:
        return self.spool_dir / f"mongoq_{name}.jsonl"

    def _disk_free_gb(self) -> float:
        try:
            self.spool_dir.mkdir(parents=True, exist_ok=True)
            return shutil.disk_usage(self.spool_dir).free / 1024**3
        except OSError:
            return 0.0

    async def _disk_append(self, st: _Shard, lines: list[str]) -> bool:
        path = self._spool_path(st.name)

        def _append() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
                f.flush()
                os.fsync(f.fileno())

        try:
            await asyncio.to_thread(_append)
        except OSError as e:
            st.last_error = f"spool: {e}"
            log.error("Не вдалося записати чергу %s на диск (%s) — лишаю в Redis/пам'яті", st.name, e)
            return False
        st.disk_n += len(lines)
        return True

    async def _spill(self, st: _Shard, docs: list[dict[str, Any]]) -> bool:
        live = [s for s in self.map.shards if s != st.name and self._writable(s)]
        mongo = await self._mongo()
        if not live or mongo is None:
            return False
        # перерозподіл між живими шардами: половина документів на одну, половина на іншу
        parts: dict[str, list[dict[str, Any]]] = {}
        for i, d in enumerate(docs):
            parts.setdefault(live[i % len(live)], []).append(d)
        try:
            await asyncio.gather(*(mongo.spill_insert(sh, part, st.name) for sh, part in parts.items()))
        except Exception as e:
            st.last_error = f"spill: {e.__class__.__name__}"
            log.warning("Перерозподіл документів %s не вдався (%s)", st.name, e.__class__.__name__)
            return False
        mongo.spill_active = True
        st.spill_n += len(docs)
        st.redistributed_total += len(docs)
        metrics.record_write("mongo", len(docs), 0.0)
        for sh, part in parts.items():
            metrics.record_write(f"shard:{sh}", len(part), 0.0)
        return True

    # ----------------------------------------------------------- дозапис

    async def _drain_once(self, st: _Shard, mongo: Any) -> int:
        n = settings.mongo_queue_drain_chunk
        # 1) spill → основна колекція (документи вже проіндексовані в ES/Neo4j)
        if st.spill_n > 0:
            for live in [s for s in self.map.shards if s != st.name]:
                docs = await mongo.spill_take(live, st.name, n)
                if docs:
                    await mongo.insert_routed(docs)
                    await mongo.spill_delete(live, [d["episode_id"] for d in docs])
                    st.spill_n = max(0, st.spill_n - len(docs))
                    self._record_drain(st, len(docs))
                    return len(docs)
            st.spill_n = 0
        # 2) диск
        if st.disk_n > 0:
            lines, new_pos = await asyncio.to_thread(self._read_spool, st.name, st.disk_pos, n)
            if lines:
                docs = [json.loads(x) for x in lines]
                await mongo.insert_routed(docs)
                await self._fanout(docs)
                st.disk_pos = new_pos
                st.disk_n = max(0, st.disk_n - len(lines))
                self._record_drain(st, len(docs))
                return len(docs)
            st.disk_n = 0
        # 3) Redis
        if st.redis_n > 0:
            redis = await self._redis()
            if redis is not None:
                key = QUEUE_KEY.format(st.name)
                items = await asyncio.wait_for(redis.queue_peek(key, n), REDIS_OP_TIMEOUT)
                if not items:
                    st.redis_n = 0
                else:
                    docs = [json.loads(x) for x in items]
                    await mongo.insert_routed(docs)
                    await self._fanout(docs)
                    await asyncio.wait_for(redis.queue_drop_head(key, len(items)), REDIS_OP_TIMEOUT)
                    st.redis_n = max(0, st.redis_n - len(items))
                    self._record_drain(st, len(docs))
                    return len(docs)
        # 4) пам'ять процесу
        if st.mem:
            items = [st.mem[i] for i in range(min(n, len(st.mem)))]
            docs = [json.loads(x) for x in items]
            await mongo.insert_routed(docs)
            await self._fanout(docs)
            for _ in items:
                st.mem.popleft()
            self._record_drain(st, len(docs))
            return len(docs)
        return 0

    def _record_drain(self, st: _Shard, n: int) -> None:
        st.drained_total += n
        metrics.record_write("mongo", n, 0.0)
        metrics.record_write(f"shard:{st.name}", n, 0.0)
        metrics.record_write(f"drained:{st.name}", n, 0.0)

    def _read_spool(self, name: str, pos: int, n: int) -> tuple[list[str], int]:
        path = self._spool_path(name)
        out: list[str] = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                f.seek(pos)
                while len(out) < n:
                    line = f.readline()
                    if not line:
                        break
                    if line.endswith("\n") and line.strip():
                        out.append(line.strip())
                    elif not line.endswith("\n"):
                        break  # недописаний рядок — дочитаємо наступного разу
                pos = f.tell() if out else pos
        except FileNotFoundError:
            return [], 0
        return out, pos

    async def _drain_shard(self, st: _Shard) -> None:
        if st.backlog == 0:
            if st.mode != MODE_QUEUE or st.disk_pos:
                await self._finish_mode(st)
            if st.overflow:
                st.overflow = False
            return
        if not self._writable(st.name) or not st.breaker.allow():
            return
        mongo = await self._mongo()
        if mongo is None:
            return
        for _ in range(DRAIN_CHUNKS_PER_TICK):
            try:
                moved = await self._drain_once(st, mongo)
            except Exception as e:
                st.breaker.record_failure()
                st.last_error = f"drain: {e.__class__.__name__}: {str(e)[:120]}"
                log.warning("Дозапис черги %s не вдався (%s) — повтор пізніше", st.name, st.last_error)
                return
            if moved <= 0:
                break
            st.breaker.record_success()
        if st.overflow and st.mode == MODE_QUEUE and st.queue_n < self.max_queue * 0.9:
            st.overflow = False
            log.warning("Черга %s нижче ліміту (%d) — генератор продовжує", st.name, st.queue_n)
        if st.backlog == 0:
            log.warning("Черга шарди %s дозаписана повністю (усього дозаписано %d)", st.name, st.drained_total)

    async def _finish_mode(self, st: _Shard) -> None:
        """Черга спорожніла після disk/redistribute — повертаємось у звичайний режим."""
        async with st.lock:
            if st.backlog:
                return
            # spool-файл міг лишитись і після redistribute (диск дозаписано в іншому режимі)
            try:
                self._spool_path(st.name).unlink(missing_ok=True)
            except OSError:
                pass
            st.disk_pos = 0
            log.warning("Шарда %s: режим %s завершено — звичайна черга в Redis", st.name, st.mode)
            st.mode = MODE_QUEUE
            await self._save_modes()

    # ------------------------------------------------------ дії адміністратора

    async def action(self, name: str, action: str) -> dict[str, Any]:
        if action not in ACTIONS:
            raise ValueError(f"Невідома дія {action}; доступні: {', '.join(ACTIONS)}")
        if name not in self._shards:
            raise KeyError(name)
        st = self._shards[name]
        async with st.lock:
            if action == "clear":
                n = await self._clear_queue(st)
                st.dropped_total += n
                if st.mode == MODE_DISK:
                    st.mode = MODE_QUEUE
                log.warning("Адміністратор очистив чергу шарди %s: видалено %d документів (втрачено свідомо)",
                            name, n)
                result = {"dropped": n}
            elif action == "disk":
                moved = await self._move_to_disk(st)
                st.mode = MODE_DISK
                log.warning("Адміністратор вивантажив чергу шарди %s на диск: %d документів → %s",
                            name, moved, self._spool_path(name))
                result = {"moved_to_disk": moved, "path": str(self._spool_path(name))}
            else:
                live = [s for s in self.map.shards if s != name and self._writable(s)]
                if not live:
                    raise RuntimeError("Немає живих шард для перерозподілу")
                st.mode = MODE_REDISTRIBUTE
                t = asyncio.create_task(self._move_to_spill(st), name=f"spill-{name}")
                self._bg.add(t)
                t.add_done_callback(self._bg.discard)
                log.warning("Адміністратор обрав перерозподіл: документи шарди %s пишуться на %s",
                            name, ", ".join(live))
                result = {"redistribute_to": live, "queued": st.queue_n}
            st.overflow = False
            await self._save_modes()
        return {"shard": name, "action": action, "mode": st.mode, **result}

    async def _clear_queue(self, st: _Shard) -> int:
        n = len(st.mem) + st.disk_n
        st.mem.clear()
        redis = await self._redis()
        if redis is not None:
            try:
                n += await asyncio.wait_for(redis.queue_size(QUEUE_KEY.format(st.name)), REDIS_OP_TIMEOUT)
                await asyncio.wait_for(redis.delete_keys(QUEUE_KEY.format(st.name)), REDIS_OP_TIMEOUT)
                st.redis_n = 0
            except Exception:
                pass
        try:
            self._spool_path(st.name).unlink(missing_ok=True)
        except OSError:
            pass
        st.disk_n = 0
        st.disk_pos = 0
        return n

    async def _move_to_disk(self, st: _Shard) -> int:
        moved = 0
        if st.mem:
            items = list(st.mem)
            if await self._disk_append(st, items):
                st.mem.clear()
                moved += len(items)
        redis = await self._redis()
        if redis is not None:
            key = QUEUE_KEY.format(st.name)
            while True:
                items = await asyncio.wait_for(redis.queue_peek(key, 2000), REDIS_OP_TIMEOUT)
                if not items or not await self._disk_append(st, items):
                    break
                await asyncio.wait_for(redis.queue_drop_head(key, len(items)), REDIS_OP_TIMEOUT)
                st.redis_n = max(0, st.redis_n - len(items))
                moved += len(items)
        return moved

    async def _move_to_spill(self, st: _Shard) -> None:
        """Перенести вже накопичену чергу на живі шарди (у фоні, порціями)."""
        redis = await self._redis()
        key = QUEUE_KEY.format(st.name)
        moved = 0
        try:
            while st.mode == MODE_REDISTRIBUTE:
                if st.mem:
                    items = [st.mem[i] for i in range(min(500, len(st.mem)))]
                    src = "mem"
                elif redis is not None and st.redis_n > 0:
                    items = await asyncio.wait_for(redis.queue_peek(key, 500), REDIS_OP_TIMEOUT)
                    src = "redis"
                else:
                    break
                if not items:
                    st.redis_n = 0
                    break
                docs = [json.loads(x) for x in items]
                if not await self._spill(st, docs):
                    break
                await self._fanout(docs)
                if src == "mem":
                    for _ in items:
                        st.mem.popleft()
                else:
                    await asyncio.wait_for(redis.queue_drop_head(key, len(items)), REDIS_OP_TIMEOUT)
                    st.redis_n = max(0, st.redis_n - len(items))
                moved += len(items)
        except Exception as e:
            log.warning("Перенесення черги %s на інші шарди перервано (%s)", st.name, e.__class__.__name__)
        log.warning("Черга шарди %s: %d документів перенесено на живі шарди", st.name, moved)

    async def set_limit(self, n: int) -> int:
        self.max_queue = max(100, int(n))
        redis = await self._redis()
        if redis is not None:
            try:
                await asyncio.wait_for(redis.set_json(LIMIT_KEY, self.max_queue), REDIS_OP_TIMEOUT)
            except Exception:
                pass
        log.warning("Ліміт черги шарди змінено: %d документів", self.max_queue)
        return self.max_queue

    async def reset(self) -> None:
        """Скидання даних (кнопка Reset): черги, spool-файли, spill-бази."""
        for st in self._shards.values():
            async with st.lock:
                await self._clear_queue(st)
                st.spill_n = 0
                st.mode = MODE_QUEUE
                st.overflow = False
                st.queued_total = st.drained_total = st.dropped_total = st.redistributed_total = 0
        await self._save_modes()
        mongo = await self._mongo()
        if mongo is not None:
            try:
                await mongo.drop_spill()
            except Exception:
                pass

    # ------------------------------------------------------ збереження стану

    async def _save_modes(self) -> None:
        redis = await self._redis()
        if redis is None:
            return
        data = {s.name: {"mode": s.mode, "disk_pos": s.disk_pos} for s in self._shards.values()}
        try:
            await asyncio.wait_for(redis.set_json(MODES_KEY, data), REDIS_OP_TIMEOUT)
        except Exception:
            pass

    async def _restore(self) -> None:
        """Після рестарту: режими, ліміт, розміри черг у Redis і на диску."""
        redis = await self._redis()
        if redis is not None:
            try:
                limit = await asyncio.wait_for(redis.get_json(LIMIT_KEY), REDIS_OP_TIMEOUT)
                if limit:
                    self.max_queue = int(limit)
                modes = await asyncio.wait_for(redis.get_json(MODES_KEY), REDIS_OP_TIMEOUT) or {}
                for name, m in modes.items():
                    st = self.shard(name)
                    st.mode = m.get("mode", MODE_QUEUE)
                    st.disk_pos = int(m.get("disk_pos", 0))
            except Exception:
                pass
        for st in self._shards.values():
            path = self._spool_path(st.name)
            if path.exists():
                lines, _ = await asyncio.to_thread(self._read_spool, st.name, st.disk_pos, 10**9)
                st.disk_n = len(lines)
                if st.disk_n:
                    log.warning("Знайдено чергу шарди %s на диску: %d документів — дозапишу", st.name, st.disk_n)
        self._restored = True

    async def _refresh_sizes(self) -> None:
        redis = await self._redis()
        if redis is not None:
            for st in self._shards.values():
                try:
                    st.redis_n = await asyncio.wait_for(redis.queue_size(QUEUE_KEY.format(st.name)), REDIS_OP_TIMEOUT)
                except Exception:
                    break
        mongo = await self._mongo()
        if mongo is None:
            return
        if not self._spill_ready and self.map.shards and all(self._writable(s) for s in self.map.shards):
            try:
                await asyncio.wait_for(mongo.ensure_spill_dbs(self.map.shards), 10.0)
                self._spill_ready = True
            except Exception as e:
                log.debug("spill-бази ще не створено: %s", e)
        totals: dict[str, int] = {}
        for live in self.map.shards:
            if not self._readable(live):
                continue
            try:
                for target, n in (await asyncio.wait_for(mongo.spill_counts(live), 2.0)).items():
                    totals[target] = totals.get(target, 0) + n
            except Exception:
                continue
        for st in self._shards.values():
            st.spill_n = totals.get(st.name, 0)
        mongo.spill_active = any(totals.values())

    # ------------------------------------------------------ фоновий цикл

    def start(self) -> None:
        if self._task is None or self._task.done():
            if self.health is not None:
                try:
                    self.health.start()
                except Exception as e:
                    log.warning("Моніторинг шард не запущено: %s", e)
            self._running = True
            self._task = asyncio.get_running_loop().create_task(self._loop(), name="shard-writer")

    async def _loop(self) -> None:
        while self._running:
            try:
                now = time.monotonic()
                if await self.ensure_ready():
                    if not self._restored:
                        await self._restore()
                    if now - self.map.loaded_at > MAP_REFRESH_SEC:
                        await self._load_map()
                        self.map.loaded_at = now
                    if now >= self._next_shows:
                        self._next_shows = now + SHOWS_REFRESH_SEC
                        await self._refresh_shows()
                    if now >= self._next_sizes:
                        self._next_sizes = now + SIZES_REFRESH_SEC
                        await self._refresh_sizes()
                    for st in list(self._shards.values()):
                        await self._drain_shard(st)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Помилка фонового циклу черг шард")
            await asyncio.sleep(TICK_SEC)

    async def stop(self) -> None:
        """Graceful shutdown: зупинити цикл, вивантажити чергу з пам'яті на диск."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        for st in self._shards.values():
            if st.mem:
                n = len(st.mem)
                if await self._disk_append(st, list(st.mem)):
                    st.mem.clear()
                    st.mode = MODE_DISK
                    log.warning("Graceful shutdown: черга шарди %s з пам'яті (%d док.) збережена на диск", st.name, n)
        await self._save_modes()
        if self.health is not None:
            self.health.close()

    # ------------------------------------------------------------ статус

    def status(self) -> dict[str, Any]:
        shards = []
        for name in self.map.shards or sorted(self._shards):
            st = self.shard(name)
            shards.append({
                "name": name,
                "state": self.state(name),
                "breaker_open": st.breaker.is_open,
                "mode": st.mode,
                "queue": {"redis": st.redis_n, "memory": len(st.mem), "disk": st.disk_n,
                          "spill": st.spill_n, "total": st.backlog},
                "overflow": st.overflow,
                "overflow_since": st.overflow_since if st.overflow else None,
                "rps": metrics.write_rps(f"shard:{name}"),
                "queued_rps": metrics.write_rps(f"queued:{name}"),
                "drained_rps": metrics.write_rps(f"drained:{name}"),
                "queued_total": st.queued_total,
                "drained_total": st.drained_total,
                "dropped_total": st.dropped_total,
                "redistributed_total": st.redistributed_total,
                "last_error": st.last_error,
            })
        return {
            "enabled": True,
            "map_loaded": self.map.loaded,
            "known_shows": len(self.map.shows),
            "max_queue": self.max_queue,
            "blocked": self.blocked(),
            "spool_dir": str(self.spool_dir),
            "disk_free_gb": round(self._disk_free_gb(), 1),
            "shards": shards,
        }
