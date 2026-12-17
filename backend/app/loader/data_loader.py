"""Генератор / завантажувач: JSONL-корпус → MongoDB → (Elasticsearch ‖ Neo4j).

Гарантія "жоден запис не втрачається":
  1. MongoDB — джерело правди. Батч пишеться в MongoDB ПЕРШИМ. Якщо MongoDB
     недоступна (вибори PRIMARY, впав шард, мережа) — той самий батч
     повторюється з експоненційною затримкою 0.25 → 5 с. Генератор не йде
     далі по файлу, поки батч не записано. Здається лише через
     settings.mongo_retry_max_sec — тоді зупиняється з помилкою, а offset
     НЕ зсувається (наступний старт почне з цього ж батчу).
  2. Після успіху в MongoDB батч паралельно пишеться в ES і Neo4j. Збій
     вторинної БД не зупиняє генератор: id ідуть в outbox (Redis), звідки
     Reconciler дозапише їх із MongoDB, коли БД повернеться.
  3. Offset (рядок у файлі + байтова позиція + номер кола) зберігається в
     Redis лише ПІСЛЯ кроків 1–2. Після рестарту продовжуємо з нього; кілька
     батчів можуть бути оброблені повторно — це безпечно, бо всі записи
     ідемпотентні (унікальний episode_id у Mongo, _id в ES, MERGE у Neo4j).

Конвеєр: запис батчу N+1 у MongoDB іде одночасно з ES/Neo4j-записом батчу N
(не більше одного батчу "в польоті"), тож пропускна здатність ≈ max(Mongo,
ES‖Neo4j), а не їх сума.

Нескінченний режим (settings.generator_infinite): після кінця файлу —
наступне коло n ≥ 2: episode_id += "_g{n}", дата публікації зсувається на
(n-1) mod 10 років назад (рік лишається правдоподібним і узгодженим із полем
year), transcript обрізається до generator_lite_transcript_chars символів.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.metrics import metrics
from app.loader.speed_controller import SpeedController, batch_size_for, clamp_speed

log = logging.getLogger("app.loader")

MONGO_TIMEOUT_SEC = 30.0
RETRY_START_SEC = 0.25
RETRY_MAX_SEC = 5.0
PROGRESS_LOG_EVERY = 5000

STATE_OFFSET = "loader:offset"
STATE_CYCLE = "loader:cycle"
STATE_BYTE = "loader:byte_offset"
STATE_KEYS = (STATE_OFFSET, STATE_CYCLE, STATE_BYTE)


def resolve_corpus(path_str: str | None = None) -> Path:
    p = Path(path_str or settings.corpus_path)
    if p.is_absolute() or p.exists():
        return p
    repo_root = Path(__file__).resolve().parents[3]
    for cand in (repo_root / p, repo_root / "data_generation" / p.name):
        if cand.exists():
            return cand
    return p


def _shift_date(published: str, years: int) -> tuple[str, int | None]:
    try:
        y, m, d = int(published[0:4]), published[5:7], published[8:10]
    except (ValueError, TypeError, IndexError):
        return published, None
    ny = y - years
    if m == "02" and d == "29" and not (ny % 4 == 0 and (ny % 100 != 0 or ny % 400 == 0)):
        d = "28"
    return f"{ny:04d}-{m}-{d}{published[10:]}", ny


def transform_for_cycle(doc: dict[str, Any], cycle: int, lite_chars: int | None = None) -> dict[str, Any]:
    """Документ для кола cycle (1 — без змін)."""
    if cycle <= 1:
        return doc
    lite = settings.generator_lite_transcript_chars if lite_chars is None else lite_chars
    d = dict(doc)
    d["episode_id"] = f"{doc['episode_id']}_g{cycle}"
    shift = (cycle - 1) % 10
    if shift and d.get("published"):
        d["published"], new_year = _shift_date(str(d["published"]), shift)
        if new_year is not None:
            d["year"] = new_year
    if isinstance(d.get("transcript"), str) and lite and len(d["transcript"]) > lite:
        d["transcript"] = d["transcript"][:lite]
    return d


class _StopRequested(Exception):
    pass


class DataLoader:
    def __init__(
        self,
        provider: Any,
        commands: Any,
        speed: SpeedController | None = None,
        corpus_path: str | Path | None = None,
        infinite: bool | None = None,
        initial_state: tuple[int, int, int] | None = None,
    ) -> None:
        self._p = provider
        self._commands = commands
        self.speed_ctl = speed or SpeedController(provider)
        self.corpus = resolve_corpus(str(corpus_path) if corpus_path else None)
        self.infinite = settings.generator_infinite if infinite is None else infinite
        self._running = False
        self._stop_event = asyncio.Event()
        self.total_loaded = 0
        self.error: str | None = None
        self.paused_reason: str | None = None
        # закомічені рядки в поточному колі / номер кола / байтова позиція у файлі
        self.offset, self.cycle, self.byte_offset = initial_state or (0, 1, 0)
        self.complete = False
        self.retries = 0
        self.last_secondary: dict[str, str] = {}

    # ------------------------------------------------------------------ control

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()

    @property
    def running(self) -> bool:
        return self._running

    async def _sleep(self, sec: float) -> None:
        """Сон, що переривається stop()."""
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=sec)
        except asyncio.TimeoutError:
            pass

    # -------------------------------------------------------------------- state

    async def _load_state(self) -> None:
        try:
            redis = await self._p.redis()
            offset, cycle, byte = await asyncio.wait_for(
                asyncio.gather(*(redis.get_json(k) for k in STATE_KEYS)), 2.0
            )
            if offset is not None or cycle is not None:
                self.offset = int(offset or 0)
                self.cycle = max(1, int(cycle or 1))
                self.byte_offset = int(byte or 0)
        except Exception as e:
            log.warning("Не вдалося прочитати offset з Redis (%s) — продовжую з поточного (%d)",
                        e.__class__.__name__, self.offset)

    async def _save_state(self, offset: int, byte_offset: int, cycle: int) -> None:
        self.offset, self.byte_offset, self.cycle = offset, byte_offset, cycle
        try:
            redis = await self._p.redis()
            await asyncio.wait_for(asyncio.gather(
                redis.set_json(STATE_OFFSET, offset),
                redis.set_json(STATE_BYTE, byte_offset),
                redis.set_json(STATE_CYCLE, cycle),
            ), 1.0)
        except Exception:
            pass  # offset лишається в пам'яті; збережемо з наступним батчем

    # --------------------------------------------------------------------- file

    def _open_at_state(self):
        f = open(self.corpus, "rb")
        size = self.corpus.stat().st_size
        if 0 < self.byte_offset <= size:
            f.seek(self.byte_offset)
            # перевірка: позиція має бути на початку рядка
            if self.byte_offset > 0:
                f.seek(self.byte_offset - 1)
                if f.read(1) != b"\n":
                    f.seek(0)
                    self._skip_lines(f, self.offset)
        elif self.offset > 0:
            self._skip_lines(f, self.offset)
        else:
            f.seek(0)
        return f

    @staticmethod
    def _skip_lines(f, n: int) -> None:
        for _ in range(n):
            if not f.readline():
                break

    @staticmethod
    def _read_batch(f, n: int) -> tuple[list[dict[str, Any]], int, int, bool]:
        """Прочитати до n непорожніх рядків → (docs, рядків спожито, байтова позиція, eof)."""
        docs: list[dict[str, Any]] = []
        consumed = 0
        eof = False
        while len(docs) < n:
            raw = f.readline()
            if not raw:
                eof = True
                break
            consumed += 1
            raw = raw.strip()
            if not raw:
                continue
            try:
                docs.append(json.loads(raw))
            except json.JSONDecodeError:
                log.warning("Пропущено некоректний JSON-рядок у корпусі")
        return docs, consumed, f.tell(), eof

    # ---------------------------------------------------------------------- run

    async def run(self) -> None:
        self._running = True
        self._stop_event.clear()
        self.error = None
        self.complete = False
        if not self.corpus.exists():
            self.error = f"Corpus file not found: {self.corpus}"
            log.error(self.error)
            self._running = False
            return

        await self._load_state()
        speed = await self.speed_ctl.fetch()
        self.speed_ctl.reset_schedule()
        log.info("Генератор стартував: %s, коло %d, offset %d, швидкість %d зап/с, нескінченний=%s",
                 self.corpus.name, self.cycle, self.offset, speed, self.infinite)

        pending: asyncio.Task | None = None
        f = await asyncio.to_thread(self._open_at_state)
        offset, cycle = self.offset, self.cycle
        next_progress = (self.total_loaded // PROGRESS_LOG_EVERY + 1) * PROGRESS_LOG_EVERY
        try:
            while self._running:
                writer = getattr(self._commands, "writer", None)
                blocked = writer.blocked() if writer is not None else None
                if blocked:
                    # backpressure: черга шарди переповнена — не читаємо нові дані, доки
                    # адміністратор не обере дію або шарда не повернеться й черга не спаде
                    if self.paused_reason != blocked:
                        log.warning("Генератор на паузі: %s", blocked)
                    self.paused_reason = blocked
                    await self._sleep(0.5)
                    self.speed_ctl.reset_schedule()
                    continue
                if self.paused_reason and self.paused_reason.startswith("Черга шарди"):
                    log.warning("Генератор продовжує після паузи черги")
                    self.paused_reason = None
                speed = await self.speed_ctl.current()
                n = self.speed_ctl.batch_size  # за дозволеною (backpressure) швидкістю
                docs, consumed, pos, eof = await asyncio.to_thread(self._read_batch, f, n)
                if docs:
                    batch = [transform_for_cycle(d, cycle) for d in docs]
                    t_cycle = time.perf_counter()
                    written = await self._write_primary(batch)
                    if written is None:
                        break  # здались або зупинка — offset батчу НЕ зсунуто
                    if pending is not None:
                        await pending
                    # відгук генератору: скільки зайняв цикл (Mongo + очікування ES/Neo4j)
                    self.speed_ctl.observe((time.perf_counter() - t_cycle) * 1000)
                    offset += consumed
                    # у ES/Neo4j — лише те, що вже в MongoDB (решта в черзі шарди, проіндексується після дозапису)
                    pending = asyncio.create_task(self._secondary(written, offset, pos, cycle))
                    self.total_loaded += len(batch)
                    if self.total_loaded >= next_progress:
                        next_progress += PROGRESS_LOG_EVERY
                        log.info("Завантажено %d записів (коло %d, offset %d, %.0f зап/с, ціль %d)",
                                 self.total_loaded, cycle, offset, metrics.write_rps("mongo"), speed)
                    await self.speed_ctl.throttle(len(batch))
                elif consumed:
                    offset += consumed  # лише порожні/биті рядки
                if eof:
                    if pending is not None:
                        await pending
                        pending = None
                    if not self.infinite:
                        self.complete = True
                        log.info("Корпус завантажено повністю: %d записів", self.total_loaded)
                        break
                    cycle += 1
                    offset = 0
                    await self._save_state(0, 0, cycle)
                    f.seek(0)
                    log.info("Кінець файлу — починаю коло %d (id з суфіксом _g%d, полегшений transcript)",
                             cycle, cycle)
        except asyncio.CancelledError:
            log.warning("Задачу генератора скасовано")
            raise
        except Exception as e:
            self.error = f"{e.__class__.__name__}: {e}"
            log.exception("Генератор аварійно зупинився")
        finally:
            if pending is not None:
                try:
                    await asyncio.shield(pending)
                except Exception:
                    log.exception("Помилка запису останнього батчу у вторинні БД")
            f.close()
            self._running = False
            await self._finish()

    async def _finish(self) -> None:
        try:
            await self._commands.flush_epoch()
        except Exception:
            pass
        try:
            es = await self._p.elastic()
            await asyncio.wait_for(es.refresh(), 5)
        except Exception:
            pass
        log.info("Генератор зупинено: усього %d записів у цій сесії (коло %d, offset %d)",
                 self.total_loaded, self.cycle, self.offset)

    async def _write_primary(self, batch: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        """Запис у MongoDB. Повертає документи, що вже в MongoDB, або None (здались / зупинка).

        Основний шлях — ShardedWriter: батч розкладається по шардах, недоступна шарда
        не гальмує інші (її документи — у чергу). Якщо карта шард ще невідома (кластер
        недоступний від самого старту) — старий шлях: повтор усього батчу з backoff.
        """
        writer = getattr(self._commands, "writer", None)
        if writer is not None and await writer.ensure_ready():
            try:
                written = await writer.write(batch)
                self.paused_reason = None
                return written
            except Exception:
                log.exception("Збій маршрутизації батчу по шардах — повтор через mongos")
        return batch if await self._write_primary_retry(batch) else None

    async def _write_primary_retry(self, batch: list[dict[str, Any]]) -> bool:
        """Запис у MongoDB з повторами того самого батчу. False — здались або зупинка.

        Повтори: експоненційний backoff 0.25 → 5 с із jitter (випадкова частка затримки),
        щоб після збою кілька клієнтів не били в кластер синхронно (retry storm); повтор
        безпечний, бо запис ідемпотентний (унікальний індекс, дублікати пропускаються).
        """
        delay = RETRY_START_SEC
        attempt = 0
        started = time.monotonic()
        while True:
            try:
                await asyncio.wait_for(self._commands.ingest_primary(batch), MONGO_TIMEOUT_SEC)
                if attempt:
                    log.warning("MongoDB знову доступна — батч з %d записів записано після %d повторів",
                                len(batch), attempt)
                self.paused_reason = None
                return True
            except Exception as e:
                attempt += 1
                self.retries += 1
                waited = time.monotonic() - started
                reason = f"{e.__class__.__name__}: {str(e)[:150]}"
                if waited >= settings.mongo_retry_max_sec:
                    self.error = (f"MongoDB недоступна понад {settings.mongo_retry_max_sec:.0f} с ({reason}). "
                                  f"Генератор зупинено, батч не втрачено — продовжить з offset {self.offset}")
                    self.paused_reason = "MongoDB недоступна — генератор зупинено"
                    log.error(self.error)
                    return False
                if not self._running:
                    self.paused_reason = None
                    return False
                self.paused_reason = f"MongoDB недоступна, повтор #{attempt}"
                wait = delay / 2 + random.uniform(0, delay / 2)  # equal jitter
                log.warning("MongoDB недоступна (%s) — повтор #%d того ж батчу через %.2f с",
                            reason, attempt, wait)
                await self._sleep(wait)
                if not self._running:
                    self.paused_reason = None
                    return False
                delay = min(delay * 2, RETRY_MAX_SEC)

    async def _secondary(self, batch: list[dict[str, Any]], offset: int, pos: int, cycle: int) -> None:
        try:
            self.last_secondary = await self._commands.ingest_secondary(batch)
        except Exception:
            # fanout сам кладе id в outbox; сюди потрапляємо лише при збої самого outbox
            log.exception("Збій запису у вторинні БД для батчу з %d записів", len(batch))
        await self._save_state(offset, pos, cycle)


class GeneratorController:
    """Керування генератором для API (старт/стоп/швидкість/статус/скидання)."""

    def __init__(self, provider: Any, commands: Any, outbox: Any) -> None:
        self._p = provider
        self._commands = commands
        self._outbox = outbox
        self.speed_ctl = SpeedController(provider)
        self.loader: DataLoader | None = None
        self.task: asyncio.Task | None = None
        self._total_before = 0

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, corpus_path: str | None = None) -> dict[str, Any]:
        if self.running:
            return {"status": "already_running"}
        if self.task is not None and self.task.done() and not self.task.cancelled():
            exc = self.task.exception()
            if exc:
                log.warning("Попередня задача генератора завершилась помилкою: %s", exc)
        state = None
        if self.loader is not None:
            self._total_before += self.loader.total_loaded
            state = (self.loader.offset, self.loader.cycle, self.loader.byte_offset)
        self.loader = DataLoader(self._p, self._commands, speed=self.speed_ctl, corpus_path=corpus_path,
                                 initial_state=state)
        self.task = asyncio.create_task(self.loader.run(), name="generator")
        return {"status": "started"}

    async def stop(self, timeout: float = 10.0) -> dict[str, Any]:
        if self.loader is not None:
            self.loader.stop()
        if self.task is not None and not self.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout)
            except (asyncio.TimeoutError, Exception):
                self.task.cancel()
        return {"status": "stopped"}

    async def set_speed(self, speed: int) -> int:
        old = self.speed_ctl.speed
        new = self.speed_ctl.set_local(clamp_speed(speed))
        try:
            redis = await self._p.redis()
            await asyncio.wait_for(redis.set_generator_speed(new), 1.0)
        except Exception as e:
            log.warning("Швидкість %d збережено лише локально — Redis недоступний (%s)", new, e.__class__.__name__)
        if new != old:
            log.info("Швидкість генератора: %d → %d записів/с (батч %d)", old, new, batch_size_for(new))
        return new

    async def get_speed(self) -> int:
        if self.running:
            return self.speed_ctl.speed
        return await self.speed_ctl.fetch()

    def status(self) -> dict[str, Any]:
        ld = self.loader
        error = ld.error if ld else None
        if error is None and self.task is not None and self.task.done() and not self.task.cancelled():
            exc = self.task.exception()
            if exc:
                error = str(exc)
        return {
            "running": self.running,
            "speed": self.speed_ctl.speed,
            "total_loaded": self._total_before + (ld.total_loaded if ld else 0),
            "error": error,
            "offset": ld.offset if ld else 0,
            "cycle": ld.cycle if ld else 1,
            "paused_reason": ld.paused_reason if ld else None,
            # додаткові поля
            "actual_rps": metrics.write_rps("mongo"),
            "batch_size": self.speed_ctl.batch_size,
            "backpressure": self.speed_ctl.bp_status(),
            "complete": ld.complete if ld else False,
            "retries": ld.retries if ld else 0,
            "corpus": str(ld.corpus) if ld else str(resolve_corpus()),
        }

    async def reset(self) -> None:
        """Зупинити генератор і очистити всі сховища та стан (offset, кеш, outbox, лічильники)."""
        await self.stop()
        self.loader = None
        self.task = None
        self._total_before = 0
        mongo = await self._p.mongo()
        await mongo.drop_all()
        for db in ("elastic", "neo4j"):
            try:
                svc = await self._p.get(db)
                await svc.drop_all()
            except Exception as e:
                log.warning("Reset: %s недоступний (%s) — його дані не очищено", db, e.__class__.__name__)
        for db in ("elastic", "neo4j"):
            await self._outbox.clear(db)
            await self._outbox.set_needs_resync(db, False)
        writer = getattr(self._commands, "writer", None)
        if writer is not None:
            await writer.reset()
        try:
            redis = await self._p.redis()
            await redis.invalidate("")
            await redis.reset_stats()
            await redis.delete_keys(*STATE_KEYS)
            await redis.bump_epoch()
        except Exception as e:
            log.warning("Reset: Redis недоступний (%s)", e.__class__.__name__)
        metrics.reset()
        log.warning("Усі дані скинуто (MongoDB, Elasticsearch, Neo4j, кеш, offset генератора)")
