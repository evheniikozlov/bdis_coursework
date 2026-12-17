#!/usr/bin/env python
"""Міграції: схема MongoDB, перенесення даних на інший сервер / в іншу БД, файли.

Запуск з кореня репозиторію::

    .venv/bin/python scripts/migrate.py schema status --uri mongodb://localhost:27017 --db podcasts
    .venv/bin/python scripts/migrate.py schema up     --uri ... --db ... [--to 2] [--dry-run] [--shard]
    .venv/bin/python scripts/migrate.py schema down   --uri ... --db ... [--to 1] [--dry-run]

    .venv/bin/python scripts/migrate.py copy --src-uri mongodb://localhost:27017 --src-db podcasts \\
        --dst-uri mongodb://other-host:27017 --dst-db podcasts [--batch 1000] [--limit N] \\
        [--resume] [--verify] [--shard]
    .venv/bin/python scripts/migrate.py verify --src-uri ... --src-db ... --dst-uri ... --dst-db ...

    .venv/bin/python scripts/migrate.py export --uri ... --db ... --out dump.jsonl.gz [--limit N]
    .venv/bin/python scripts/migrate.py import --uri ... --db ... --in dump.jsonl.gz [--shard]

Як працює `copy` (міграція даних на інший сервер / в іншу базу):
  1. на цілі застосовуються міграції схеми (`schema up`), а з `--shard` і
     цілі-mongos — ще enableSharding + shardCollection {show_id: "hashed"};
  2. джерело читається курсором, відсортованим за `_id`, батчами;
  3. кожен документ проходить через ODM `EpisodeDocument` (валідація +
     upcaster-и старих версій схеми) і пишеться `insert_many(ordered=False)`;
     дублікати натурального ключа (E11000) ігноруються → копіювання
     ідемпотентне, його можна безпечно повторювати;
  4. після кожного батча останній `_id` пишеться в чекпоінт
     (`.migrate_checkpoint.json`) → `--resume` продовжує з місця зупинки, а
     повторний `--resume` після завершення дозаливає лише нові документи;
  5. `--verify`: рівність кількостей + 100 випадкових документів джерела
     порівнюються з ціллю за стабільним хешем (SHA-256 канонічного JSON).

Міграція на БД ІНШОГО ТИПУ (Elasticsearch, Neo4j) робиться не цим скриптом,
а наявним ендпоінтом `POST /api/admin/resync/{elastic|neo4j}` (роутер
`app/routers/admin.py` → `Reconciler.start_resync`): цільова БД повністю
перебудовується з MongoDB (джерело істини) — `mongo.iter_all()` батчами по
500, ідемпотентно, outbox очищається перед стартом; прогрес —
`GET /api/admin/resync` ({running, done, total, error, ...}).
Тобто нова інсталяція ES/Neo4j = підняти порожній сервіс, вказати його
ELASTIC_URL / NEO4J_URI і викликати resync.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from bson import json_util  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app.core.odm import EpisodeDocument, Repository  # noqa: E402
from app.migrations.runner import MigrationRunner, ensure_sharding  # noqa: E402

log = logging.getLogger("migrate")

DEFAULT_URI = os.environ.get("MIGRATE_MONGO_URI", "mongodb://localhost:27017")
DEFAULT_DB = os.environ.get("MONGO_DB", "podcasts")
COLLECTION = EpisodeDocument.__collection__
CHECKPOINT = ".migrate_checkpoint.json"
PROGRESS_EVERY_SEC = 2.0


# ================================================================ утиліти


def redact(uri: str) -> str:
    """Прибрати пароль з URI (для логів і чекпоінта)."""
    parts = urlsplit(uri)
    if "@" not in parts.netloc:
        return uri
    creds, host = parts.netloc.rsplit("@", 1)
    user = creds.split(":", 1)[0]
    return urlunsplit(parts._replace(netloc=f"{user}:***@{host}"))


def fingerprint(src_uri: str, src_db: str, dst_uri: str, dst_db: str) -> str:
    raw = f"{src_uri}|{src_db}|{dst_uri}|{dst_db}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def canonical(doc: dict[str, Any]) -> dict[str, Any]:
    """Документ у канонічному вигляді (через ODM: без _id, з upcasting)."""
    return EpisodeDocument.from_mongo(doc).to_mongo()


def stable_hash(doc: dict[str, Any]) -> str:
    """Стабільний хеш вмісту документа: не залежить від _id і порядку полів."""
    body = json.dumps(canonical(doc), sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


class Checkpoint:
    """Файл прогресу копіювання: останній скопійований _id джерела."""

    def __init__(self, path: str | Path, fp: str, src: str, dst: str) -> None:
        self.path = Path(path)
        self.fp, self.src, self.dst = fp, src, dst
        self.last_id: Any = None
        self.copied = 0
        self.done = False

    def load(self) -> bool:
        if not self.path.exists():
            return False
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("fingerprint") != self.fp:
            raise SystemExit(
                f"Чекпоінт {self.path} належить іншій парі джерело/ціль "
                f"({data.get('src')} → {data.get('dst')}); видаліть його або запустіть без --resume"
            )
        self.last_id = json_util.loads(data["last_id"]) if data.get("last_id") else None
        self.copied = int(data.get("copied", 0))
        self.done = bool(data.get("done", False))
        return True

    def save(self) -> None:
        data = {
            "fingerprint": self.fp,
            "src": self.src,
            "dst": self.dst,
            "last_id": json_util.dumps(self.last_id) if self.last_id is not None else None,
            "copied": self.copied,
            "done": self.done,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)  # атомарно: чекпоінт ніколи не буде «наполовину записаним»


class Progress:
    def __init__(self, what: str) -> None:
        self.what = what
        self.t0 = self.last = time.perf_counter()
        self.n = 0

    def add(self, n: int, force: bool = False) -> None:
        self.n += n
        now = time.perf_counter()
        if force or now - self.last >= PROGRESS_EVERY_SEC:
            self.last = now
            log.info("%s: %d док (%.0f док/с)", self.what, self.n, self.rate)

    @property
    def rate(self) -> float:
        return self.n / max(time.perf_counter() - self.t0, 1e-9)


def _to_models(docs: list[dict], stats: dict[str, int]) -> list[EpisodeDocument]:
    out = []
    for d in docs:
        try:
            out.append(EpisodeDocument.from_mongo(d))
        except (ValidationError, ValueError, LookupError) as e:
            stats["invalid"] += 1
            if stats["invalid"] <= 5:
                log.warning("Пропущено невалідний документ %s: %s", d.get("episode_id") or d.get("_id"), str(e)[:200])
    return out


# ================================================================ ядро (працює з колекціями — тестується фейками)


async def prepare_target(client: Any, db_name: str, *, shard: bool = False) -> None:
    """Підготувати ціль: (опційно) шардування + усі міграції схеми."""
    if shard:
        await ensure_sharding(client, db_name, COLLECTION)
    await MigrationRunner(client[db_name]).up()


async def copy_collection(
    src: Any,
    dst: Any,
    *,
    batch: int = 1000,
    limit: int | None = None,
    checkpoint: Checkpoint | None = None,
) -> dict[str, Any]:
    """Потоково скопіювати src → dst (motor-колекції). Ідемпотентно, з чекпоінтом."""
    repo = Repository(EpisodeDocument, dst)
    flt: dict[str, Any] = {}
    if checkpoint is not None and checkpoint.last_id is not None:
        flt = {"_id": {"$gt": checkpoint.last_id}}
        log.info("Продовження з _id > %s (раніше скопійовано %d)", checkpoint.last_id, checkpoint.copied)
    stats = {"read": 0, "inserted": 0, "duplicates": 0, "invalid": 0}
    progress = Progress("copy")
    cursor = src.find(flt, sort=[("_id", 1)], batch_size=batch)
    if limit:
        cursor = cursor.limit(limit)

    buf: list[dict] = []
    last_id = checkpoint.last_id if checkpoint else None

    async def flush() -> None:
        nonlocal buf
        if not buf:
            return
        models = _to_models(buf, stats)
        inserted = await repo.insert_many(models, ordered=False)
        stats["inserted"] += inserted
        stats["duplicates"] += len(models) - inserted
        stats["read"] += len(buf)
        if checkpoint is not None:
            checkpoint.last_id = last_id
            checkpoint.copied += len(buf)
            checkpoint.save()
        progress.add(len(buf))
        buf = []

    async for doc in cursor:
        buf.append(doc)
        last_id = doc["_id"]
        if len(buf) >= batch:
            await flush()
    await flush()
    if checkpoint is not None:
        checkpoint.done = limit is None or stats["read"] < limit
        checkpoint.save()
    stats["last_id"] = last_id
    stats["docs_per_sec"] = round(progress.rate, 1)
    stats["elapsed_sec"] = round(time.perf_counter() - progress.t0, 2)
    return stats


async def verify_collections(src: Any, dst: Any, *, upto_id: Any = None, sample: int = 100) -> dict[str, Any]:
    """Перевірка: кількість + вибірка документів, порівняна за стабільним хешем."""
    flt = {"_id": {"$lte": upto_id}} if upto_id is not None else {}
    src_count = await src.count_documents(flt)
    dst_count = await dst.count_documents({})
    docs = await src.aggregate([{"$match": flt}, {"$sample": {"size": sample}}]).to_list(length=sample)
    missing, mismatched = [], []
    for d in docs:
        key = EpisodeDocument.from_mongo(d).key_filter()  # targeted: містить show_id
        other = await dst.find_one(key)
        if other is None:
            missing.append(key)
        elif stable_hash(other) != stable_hash(d):
            mismatched.append(key)
    res = {
        "src_count": src_count,
        "dst_count": dst_count,
        "count_ok": src_count == dst_count,
        "sampled": len(docs),
        "missing": missing,
        "mismatched": mismatched,
    }
    res["ok"] = res["count_ok"] and not missing and not mismatched
    return res


def _open(path: str | Path, mode: str):
    return gzip.open(path, mode + "t", encoding="utf-8") if str(path).endswith(".gz") else open(path, mode, encoding="utf-8")


async def export_jsonl(src: Any, path: str | Path, *, limit: int | None = None, batch: int = 1000) -> dict[str, int]:
    """Вивантажити колекцію у JSONL(.gz) — канонічний вигляд ODM (без _id, з _schema_v)."""
    stats = {"written": 0, "invalid": 0}
    progress = Progress("export")
    cursor = src.find({}, sort=[("_id", 1)], batch_size=batch)
    if limit:
        cursor = cursor.limit(limit)
    with _open(path, "w") as f:
        async for doc in cursor:
            try:
                data = canonical(doc)
            except (ValidationError, ValueError, LookupError):
                stats["invalid"] += 1
                continue
            f.write(json.dumps(data, ensure_ascii=False, default=str) + "\n")
            stats["written"] += 1
            progress.add(1)
    return stats


async def import_jsonl(dst: Any, path: str | Path, *, batch: int = 1000) -> dict[str, int]:
    """Завантажити JSONL(.gz) у колекцію: ODM-валідація + upcasting, ідемпотентно."""
    repo = Repository(EpisodeDocument, dst)
    stats = {"read": 0, "inserted": 0, "duplicates": 0, "invalid": 0}
    progress = Progress("import")
    buf: list[dict] = []

    async def flush() -> None:
        nonlocal buf
        models = _to_models(buf, stats)
        inserted = await repo.insert_many(models, ordered=False)
        stats["inserted"] += inserted
        stats["duplicates"] += len(models) - inserted
        stats["read"] += len(buf)
        progress.add(len(buf))
        buf = []

    with _open(path, "r") as f:
        for line in f:
            if line.strip():
                buf.append(json.loads(line))
            if len(buf) >= batch:
                await flush()
    if buf:
        await flush()
    return stats


# ================================================================ команди CLI


def _client(uri: str):
    from motor.motor_asyncio import AsyncIOMotorClient

    return AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)


async def cmd_schema(a: argparse.Namespace) -> int:
    client = _client(a.uri)
    try:
        db = client[a.db]
        runner = MigrationRunner(db)
        if a.action == "status":
            rows = await runner.status()
            print(f"База: {redact(a.uri)} / {a.db}")
            print(f"{'версія':<8}{'назва':<28}{'стан':<12}{'застосовано':<22}{'мс':>8}")
            for m, doc in rows:
                when = doc["applied_at"].strftime("%Y-%m-%d %H:%M:%S") if doc else "-"
                ms = f"{doc.get('duration_ms', 0):.0f}" if doc else "-"
                print(f"{m.version:04d}    {m.name:<28}{'applied' if doc else 'PENDING':<12}{when:<22}{ms:>8}")
            print(f"Поточна версія схеми: {await runner.current_version():04d}")
        elif a.action == "up":
            if a.shard and not a.dry_run:
                await ensure_sharding(client, a.db, COLLECTION)
            done = await runner.up(to=a.to, dry_run=a.dry_run)
            print(f"{'[dry-run] ' if a.dry_run else ''}застосовано: {[m.label for m in done]}")
        else:
            done = await runner.down(to=a.to, dry_run=a.dry_run)
            print(f"{'[dry-run] ' if a.dry_run else ''}відкочено: {[m.label for m in done]}")
        return 0
    finally:
        client.close()


def _print_verify(res: dict[str, Any]) -> None:
    print(
        f"verify: src={res['src_count']} dst={res['dst_count']} "
        f"кількість={'OK' if res['count_ok'] else 'РІЗНИТЬСЯ'}; "
        f"вибірка {res['sampled']}: відсутні={len(res['missing'])}, розбіжні={len(res['mismatched'])} "
        f"→ {'OK' if res['ok'] else 'FAIL'}"
    )
    for k in (res["missing"] + res["mismatched"])[:10]:
        print(f"  проблема: {k}")


async def cmd_copy(a: argparse.Namespace) -> int:
    if (a.src_uri, a.src_db) == (a.dst_uri, a.dst_db):
        raise SystemExit("Джерело і ціль збігаються — копіювати нікуди")
    src_c, dst_c = _client(a.src_uri), _client(a.dst_uri)
    try:
        src, dst = src_c[a.src_db][COLLECTION], dst_c[a.dst_db][COLLECTION]
        cp = Checkpoint(
            a.checkpoint,
            fingerprint(a.src_uri, a.src_db, a.dst_uri, a.dst_db),
            f"{redact(a.src_uri)}/{a.src_db}",
            f"{redact(a.dst_uri)}/{a.dst_db}",
        )
        if a.resume:
            if not cp.load():
                log.info("Чекпоінта %s немає — копіювання з початку", a.checkpoint)
        elif Path(a.checkpoint).exists():
            log.warning("Наявний чекпоінт %s буде перезаписано (без --resume)", a.checkpoint)

        if not a.skip_schema:
            log.info("Підготовка цілі %s/%s: міграції схеми%s", redact(a.dst_uri), a.dst_db, " + шардування" if a.shard else "")
            await prepare_target(dst_c, a.dst_db, shard=a.shard)

        log.info("Копіювання %s/%s → %s/%s (batch=%d)", cp.src, COLLECTION, cp.dst, COLLECTION, a.batch)
        stats = await copy_collection(src, dst, batch=a.batch, limit=a.limit, checkpoint=cp)
        print(
            f"copy: прочитано={stats['read']} вставлено={stats['inserted']} "
            f"дублікатів={stats['duplicates']} невалідних={stats['invalid']} "
            f"за {stats['elapsed_sec']} с ({stats['docs_per_sec']} док/с); "
            f"усього за всі запуски={cp.copied}, чекпоінт={a.checkpoint}"
        )
        if a.verify:
            res = await verify_collections(src, dst, upto_id=cp.last_id, sample=a.sample)
            _print_verify(res)
            return 0 if res["ok"] else 2
        return 0
    finally:
        src_c.close()
        dst_c.close()


async def cmd_verify(a: argparse.Namespace) -> int:
    src_c, dst_c = _client(a.src_uri), _client(a.dst_uri)
    try:
        res = await verify_collections(src_c[a.src_db][COLLECTION], dst_c[a.dst_db][COLLECTION], sample=a.sample)
        _print_verify(res)
        return 0 if res["ok"] else 2
    finally:
        src_c.close()
        dst_c.close()


async def cmd_export(a: argparse.Namespace) -> int:
    client = _client(a.uri)
    try:
        stats = await export_jsonl(client[a.db][COLLECTION], a.out, limit=a.limit, batch=a.batch)
        print(f"export: записано {stats['written']} док у {a.out} (невалідних {stats['invalid']}), схема v{EpisodeDocument.__schema_version__}")
        return 0
    finally:
        client.close()


async def cmd_import(a: argparse.Namespace) -> int:
    client = _client(a.uri)
    try:
        if not a.skip_schema:
            await prepare_target(client, a.db, shard=a.shard)
        stats = await import_jsonl(client[a.db][COLLECTION], a.input, batch=a.batch)
        print(
            f"import: прочитано={stats['read']} вставлено={stats['inserted']} "
            f"дублікатів={stats['duplicates']} невалідних={stats['invalid']}"
        )
        return 0
    finally:
        client.close()


# ================================================================ argparse


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="migrate.py",
        description="Міграції MongoDB: схема (індекси), копіювання даних на інший сервер/БД, експорт/імпорт JSONL.",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="детальний лог (DEBUG)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("schema", help="версіоновані міграції схеми (журнал у колекції _migrations)")
    s.add_argument("action", choices=["status", "up", "down"], help="status — стан; up — застосувати; down — відкотити")
    s.add_argument("--uri", default=DEFAULT_URI, help=f"MongoDB URI (за замовчуванням {DEFAULT_URI})")
    s.add_argument("--db", default=DEFAULT_DB, help=f"назва бази (за замовчуванням {DEFAULT_DB})")
    s.add_argument("--to", type=int, help="цільова версія (up: до неї включно; down: відкотити все вище неї)")
    s.add_argument("--dry-run", action="store_true", help="лише показати план, нічого не змінювати")
    s.add_argument("--shard", action="store_true", help="(up) шардувати колекцію по {show_id: hashed}, якщо це mongos")

    c = sub.add_parser("copy", help="перенести дані в іншу БД або на інший сервер")
    c.add_argument("--src-uri", default=DEFAULT_URI, help="URI джерела")
    c.add_argument("--src-db", default=DEFAULT_DB, help="база джерела")
    c.add_argument("--dst-uri", required=True, help="URI цілі (інший сервер або той самий)")
    c.add_argument("--dst-db", required=True, help="база цілі")
    c.add_argument("--batch", type=int, default=1000, help="розмір батча (за замовчуванням 1000)")
    c.add_argument("--limit", type=int, help="скопіювати не більше N документів за цей запуск")
    c.add_argument("--resume", action="store_true", help="продовжити з чекпоінта")
    c.add_argument("--verify", action="store_true", help="після копіювання перевірити кількість і вибірку документів")
    c.add_argument("--sample", type=int, default=100, help="розмір вибірки для --verify (за замовчуванням 100)")
    c.add_argument("--shard", action="store_true", help="на цілі-mongos: enableSharding + shardCollection {show_id: hashed}")
    c.add_argument("--skip-schema", action="store_true", help="не запускати міграції схеми на цілі")
    c.add_argument("--checkpoint", default=CHECKPOINT, help=f"файл чекпоінта (за замовчуванням {CHECKPOINT})")

    v = sub.add_parser("verify", help="порівняти джерело і ціль без копіювання")
    v.add_argument("--src-uri", default=DEFAULT_URI)
    v.add_argument("--src-db", default=DEFAULT_DB)
    v.add_argument("--dst-uri", required=True)
    v.add_argument("--dst-db", required=True)
    v.add_argument("--sample", type=int, default=100)

    e = sub.add_parser("export", help="вивантажити епізоди у файл JSONL (.gz — зі стисненням)")
    e.add_argument("--uri", default=DEFAULT_URI)
    e.add_argument("--db", default=DEFAULT_DB)
    e.add_argument("--out", required=True, help="шлях до файлу .jsonl або .jsonl.gz")
    e.add_argument("--limit", type=int, help="не більше N документів")
    e.add_argument("--batch", type=int, default=1000)

    i = sub.add_parser("import", help="завантажити епізоди з файлу JSONL(.gz)")
    i.add_argument("--uri", default=DEFAULT_URI)
    i.add_argument("--db", default=DEFAULT_DB)
    i.add_argument("--in", dest="input", required=True, help="шлях до файлу .jsonl або .jsonl.gz")
    i.add_argument("--batch", type=int, default=1000)
    i.add_argument("--shard", action="store_true", help="на цілі-mongos: шардувати колекцію")
    i.add_argument("--skip-schema", action="store_true", help="не запускати міграції схеми на цілі")
    return p


COMMANDS: dict[str, Callable[[argparse.Namespace], Any]] = {
    "schema": cmd_schema,
    "copy": cmd_copy,
    "verify": cmd_verify,
    "export": cmd_export,
    "import": cmd_import,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("pymongo").setLevel(logging.WARNING)
    return asyncio.run(COMMANDS[args.cmd](args))


if __name__ == "__main__":
    sys.exit(main())
