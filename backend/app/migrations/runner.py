"""Раннер міграцій схеми MongoDB (аналог Alembic/Flyway для Mongo).

* Міграції — модулі `app/migrations/mNNNN_<назва>.py` з корутинами
  `async def up(db)` і `async def down(db)` (db — motor `AsyncIOMotorDatabase`).
* Застосовані версії зберігаються в колекції `_migrations`:
  `{_id: version, name, applied_at, duration_ms}`.
* `up()` застосовує лише відсутні версії, строго за зростанням; повторний
  запуск — no-op (ідемпотентно). `down()` відкочує у зворотному порядку.
* `dry_run=True` лише показує план і нічого не змінює в БД.

Самі операції над індексами також ідемпотентні (`ensure_index`): створення
індексу, що вже існує з тим самим ключем, — no-op; конфлікти
IndexOptionsConflict (85) / IndexKeySpecsConflict (86) логуються зрозуміло.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pymongo import IndexModel
from pymongo.errors import OperationFailure

log = logging.getLogger("app.migrations")

MIGRATIONS_COLLECTION = "_migrations"
EPISODES = "episodes"
SHARD_KEY = {"show_id": "hashed"}

INDEX_OPTIONS_CONFLICT = 85
INDEX_KEY_SPECS_CONFLICT = 86
INDEX_NOT_FOUND = 27
NAMESPACE_NOT_FOUND = 26

_MODULE_RE = re.compile(r"^m(\d{4})_(\w+)$")

MigrationFn = Callable[[Any], Awaitable[None]]


class MigrationError(RuntimeError):
    """Міграцію неможливо застосувати (конфлікт схеми, відсутній модуль тощо)."""


# ---------------------------------------------------------------- хелпери для міграцій


def _norm_key(key: Any, weights: dict | None = None) -> tuple:
    """Нормалізований ключ індексу для порівняння.

    Текстові індекси сервер зберігає як {_fts: "text", _ftsx: 1} + weights,
    тому для них порівнюємо множину текстових полів.
    """
    items = list(key.items()) if isinstance(key, dict) else [tuple(k) for k in key]
    if any(f == "_fts" for f, _ in items) or any(v == "text" for _, v in items):
        fields = set(weights or {}) or {f for f, v in items if v == "text"}
        return ("text", tuple(sorted(fields)))
    return tuple((f, v if isinstance(v, str) else int(v)) for f, v in items)


async def ensure_index(coll: Any, model: IndexModel) -> bool:
    """Ідемпотентно створити індекс. True — створено, False — вже був (no-op)."""
    spec = model.document
    name = spec["name"]
    want = _norm_key(spec["key"], spec.get("weights"))
    existing = await coll.index_information()
    if name in existing:
        have = _norm_key(existing[name]["key"], existing[name].get("weights"))
        if have == want:
            log.info("  індекс %s.%s вже існує з тим самим ключем — пропуск", coll.name, name)
            return False
        raise MigrationError(
            f"індекс {coll.name}.{name} вже існує з ІНШИМ ключем ({have} ≠ {want}); "
            f"видаліть його вручну або створіть нову міграцію з іншою назвою"
        )
    try:
        await coll.create_indexes([model])
    except OperationFailure as e:
        if e.code in (INDEX_OPTIONS_CONFLICT, INDEX_KEY_SPECS_CONFLICT):
            kind = "IndexOptionsConflict" if e.code == INDEX_OPTIONS_CONFLICT else "IndexKeySpecsConflict"
            log.warning(
                "  індекс %s.%s: %s — еквівалентний індекс уже є під іншою назвою/опціями, "
                "пропуск (%s)",
                coll.name, name, kind, (e.details or {}).get("errmsg", e),
            )
            return False
        raise
    log.info("  створено індекс %s.%s", coll.name, name)
    return True


async def drop_index_if_exists(coll: Any, name: str, *, tolerate_errors: bool = False) -> bool:
    """Видалити індекс, якщо він є. True — видалено."""
    existing = await coll.index_information()
    if name not in existing:
        log.info("  індексу %s.%s немає — пропуск", coll.name, name)
        return False
    try:
        await coll.drop_index(name)
    except OperationFailure as e:
        if e.code in (INDEX_NOT_FOUND, NAMESPACE_NOT_FOUND):
            return False
        if tolerate_errors:
            log.warning("  індекс %s.%s не видалено: %s", coll.name, name, (e.details or {}).get("errmsg", e))
            return False
        raise
    log.info("  видалено індекс %s.%s", coll.name, name)
    return True


async def is_mongos(client: Any) -> bool:
    hello = await client.admin.command("hello")
    return hello.get("msg") == "isdbgrid"


async def ensure_sharding(client: Any, db_name: str, collection: str = EPISODES, key: dict | None = None) -> bool:
    """Ідемпотентно шардувати колекцію (лише через mongos). True — шардовано зараз."""
    key = key or SHARD_KEY
    ns = f"{db_name}.{collection}"
    if not await is_mongos(client):
        log.warning("Ціль не є mongos — шардування пропущено (%s)", ns)
        return False
    meta = await client.config.collections.find_one({"_id": ns})
    if meta and not meta.get("dropped", False):
        log.info("%s вже шардована по %s", ns, meta.get("key"))
        return False
    try:
        await client.admin.command("enableSharding", db_name)
    except OperationFailure as e:  # уже ввімкнено / не потрібно в 7.x
        log.debug("enableSharding(%s): %s", db_name, e)
    await client.admin.command("shardCollection", ns, key=key)
    log.info("%s шардовано по %s", ns, key)
    return True


# ---------------------------------------------------------------- реєстр міграцій


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: MigrationFn
    down: MigrationFn
    description: str = ""

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


def discover(package: str = "app.migrations") -> list[Migration]:
    """Знайти всі модулі mNNNN_*.py у пакеті, відсортовані за версією."""
    pkg = importlib.import_module(package)
    found: list[Migration] = []
    for info in pkgutil.iter_modules(pkg.__path__):
        m = _MODULE_RE.match(info.name)
        if not m:
            continue
        mod = importlib.import_module(f"{package}.{info.name}")
        up, down = getattr(mod, "up", None), getattr(mod, "down", None)
        if not callable(up) or not callable(down):
            raise MigrationError(f"{info.name}: потрібні функції up(db) і down(db)")
        doc = (mod.__doc__ or "").strip().splitlines()
        found.append(Migration(int(m.group(1)), m.group(2), up, down, doc[0] if doc else ""))
    found.sort(key=lambda x: x.version)
    versions = [x.version for x in found]
    if len(versions) != len(set(versions)):
        raise MigrationError(f"дублікати версій міграцій: {versions}")
    return found


# ---------------------------------------------------------------- раннер


class MigrationRunner:
    """Застосовує/відкочує міграції й веде журнал у `_migrations`."""

    def __init__(self, db: Any, migrations: list[Migration] | None = None) -> None:
        self.db = db
        self.migrations = sorted(migrations if migrations is not None else discover(), key=lambda m: m.version)
        self.journal = db[MIGRATIONS_COLLECTION]

    async def applied(self) -> dict[int, dict[str, Any]]:
        docs = await self.journal.find({}).to_list(length=None)
        return {int(d["_id"]): d for d in docs}

    async def status(self) -> list[tuple[Migration, dict[str, Any] | None]]:
        applied = await self.applied()
        return [(m, applied.get(m.version)) for m in self.migrations]

    async def current_version(self) -> int:
        applied = await self.applied()
        return max(applied, default=0)

    async def pending(self, to: int | None = None) -> list[Migration]:
        applied = await self.applied()
        return [m for m in self.migrations if m.version not in applied and (to is None or m.version <= to)]

    async def up(self, to: int | None = None, dry_run: bool = False) -> list[Migration]:
        """Застосувати всі відсутні міграції (до `to` включно)."""
        plan = await self.pending(to)
        if not plan:
            log.info("Схема актуальна — нових міграцій немає")
            return []
        for m in plan:
            if dry_run:
                log.info("[dry-run] застосувала б %s — %s", m.label, m.description)
                continue
            log.info("→ up %s — %s", m.label, m.description)
            t0 = time.perf_counter()
            await m.up(self.db)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            await self.journal.replace_one(
                {"_id": m.version},
                {"_id": m.version, "name": m.name, "applied_at": datetime.now(timezone.utc), "duration_ms": ms},
                upsert=True,
            )
            log.info("✓ %s застосовано за %.1f мс", m.label, ms)
        return plan

    async def down(self, to: int | None = None, dry_run: bool = False) -> list[Migration]:
        """Відкотити застосовані міграції з версією > `to` (за замовчуванням — одну останню)."""
        applied = await self.applied()
        if not applied:
            log.info("Немає застосованих міграцій — нічого відкочувати")
            return []
        if to is None:
            to = max((v for v in applied if v < max(applied)), default=0)
        by_version = {m.version: m for m in self.migrations}
        plan: list[Migration] = []
        for v in sorted((v for v in applied if v > to), reverse=True):
            if v not in by_version:
                raise MigrationError(f"версія {v} є в журналі, але модуля міграції немає — відкат неможливий")
            plan.append(by_version[v])
        for m in plan:
            if dry_run:
                log.info("[dry-run] відкотила б %s — %s", m.label, m.description)
                continue
            log.info("← down %s — %s", m.label, m.description)
            await m.down(self.db)
            await self.journal.delete_one({"_id": m.version})
            log.info("✓ %s відкочено", m.label)
        return plan
