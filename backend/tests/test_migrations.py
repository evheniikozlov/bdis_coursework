"""Міграції: раннер схеми (app.migrations) і перенесення даних (scripts/migrate.py).

Юніт-тести — на in-memory фейках (tests/test_odm.py). Тести з реальною
MongoDB вимкнені за замовчуванням: потрібні RUN_REAL_MIGRATION_TESTS=1 і
доступний mongos (MIGRATE_TEST_URI, за замовчуванням mongodb://localhost:27017).
Вони працюють лише з базами podcasts_migr_test* і видаляють їх наприкінці.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from pathlib import Path

import pytest
from bson import ObjectId
from pymongo import ASCENDING, IndexModel

from app.migrations import Migration, MigrationError, MigrationRunner, discover
from app.migrations.runner import MIGRATIONS_COLLECTION, ensure_index
from app.services.mongodb_service import INDEXES as SERVICE_INDEXES
from tests.conftest import make_episode
from tests.test_odm import FakeCollection, FakeDB

ROOT = Path(__file__).resolve().parents[2]


def _load_cli():
    spec = importlib.util.spec_from_file_location("migrate_cli", ROOT / "scripts" / "migrate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cli = _load_cli()


# ====================================================================== раннер


def _recording(versions, log):
    def mk(v):
        async def up(db):
            log.append(("up", v))

        async def down(db):
            log.append(("down", v))

        return Migration(v, f"m{v}", up, down, f"міграція {v}")

    return [mk(v) for v in versions]


async def test_runner_applies_in_order_and_is_idempotent():
    db, calls = FakeDB(), []
    runner = MigrationRunner(db, _recording([3, 1, 2], calls))
    done = await runner.up()
    assert [m.version for m in done] == [1, 2, 3]
    assert calls == [("up", 1), ("up", 2), ("up", 3)]
    journal = db[MIGRATIONS_COLLECTION].docs
    assert sorted(d["_id"] for d in journal) == [1, 2, 3]
    assert all({"name", "applied_at", "duration_ms"} <= set(d) for d in journal)
    assert await runner.up() == []
    assert len(calls) == 3
    assert await runner.current_version() == 3


async def test_runner_skips_already_applied_and_respects_to():
    db, calls = FakeDB(), []
    await db[MIGRATIONS_COLLECTION].insert_one({"_id": 2, "name": "m2"})
    runner = MigrationRunner(db, _recording([1, 2, 3, 4], calls))
    assert [m.version for m in await runner.up(to=3)] == [1, 3]
    assert calls == [("up", 1), ("up", 3)]
    status = {m.version: doc is not None for m, doc in await runner.status()}
    assert status == {1: True, 2: True, 3: True, 4: False}


async def test_runner_dry_run_changes_nothing():
    db, calls = FakeDB(), []
    runner = MigrationRunner(db, _recording([1, 2], calls))
    assert len(await runner.up(dry_run=True)) == 2
    assert calls == [] and db[MIGRATIONS_COLLECTION].docs == []
    await runner.up()
    assert len(await runner.down(to=0, dry_run=True)) == 2
    assert calls == [("up", 1), ("up", 2)] and len(db[MIGRATIONS_COLLECTION].docs) == 2


async def test_runner_down_reverses():
    db, calls = FakeDB(), []
    runner = MigrationRunner(db, _recording([1, 2, 3], calls))
    await runner.up()
    calls.clear()
    assert [m.version for m in await runner.down()] == [3]  # за замовчуванням — один крок
    assert [m.version for m in await runner.down(to=0)] == [2, 1]
    assert calls == [("down", 3), ("down", 2), ("down", 1)]
    assert db[MIGRATIONS_COLLECTION].docs == []
    assert await runner.down() == []


async def test_runner_down_unknown_version_fails():
    db = FakeDB()
    await db[MIGRATIONS_COLLECTION].insert_one({"_id": 9, "name": "ghost"})
    with pytest.raises(MigrationError):
        await MigrationRunner(db, _recording([1], [])).down(to=0)


def test_discover_finds_versioned_modules():
    ms = discover()
    assert [m.version for m in ms] == [1, 2, 3, 4]
    assert [m.label for m in ms] == ["0001_base_indexes", "0002_compound_filter_sort", "0003_text_title",
                                     "0004_esr_duration"]
    assert all(m.description for m in ms)


# ====================================================================== реальні міграції на фейку


async def test_real_migrations_match_service_indexes():
    db = FakeDB()
    await MigrationRunner(db).up()
    names = set(db["episodes"].indexes) - {"_id_"}
    assert names == {m.document["name"] for m in SERVICE_INDEXES}
    text = db["episodes"].indexes["text_title"]
    assert text["weights"] == {"title": 3, "show_title": 1} and text["default_language"] == "english"
    assert db["episodes"].indexes["show_id_1_episode_id_1"]["unique"] is True


async def test_migrations_on_existing_db_are_noop(caplog):
    """БД, створена MongoService (усі індекси вже є), але без журналу → лише журнал."""
    db = FakeDB()
    await db["episodes"].create_indexes(SERVICE_INDEXES)
    db["episodes"].calls.clear()
    with caplog.at_level(logging.INFO, logger="app.migrations"):
        assert len(await MigrationRunner(db).up()) == 4
    # Індекси, що вже є, не перебудовуються; 0001/0002 тимчасово створюють історичні індекси,
    # які 0004 потім замінює — кінцевий набір збігається з сервісним
    service = {m.document["name"] for m in SERVICE_INDEXES}
    created = {name for op, name in db["episodes"].calls if op == "create_index"}
    assert not (created & service)
    assert set(db["episodes"].indexes) - {"_id_"} == service
    assert "вже існує" in caplog.text
    assert len(db[MIGRATIONS_COLLECTION].docs) == 4


async def test_m0003_replaces_legacy_text_index():
    db = FakeDB()
    await db["episodes"].create_indexes(
        [IndexModel([("title", "text"), ("description", "text")], name="text_title_description")]
    )
    await MigrationRunner(db).up()
    idx = db["episodes"].indexes
    assert "text_title_description" not in idx and "text_title" in idx
    assert db["episodes"].calls.index(("drop_index", "text_title_description")) < db["episodes"].calls.index(
        ("create_index", "text_title")
    )


async def test_full_down_removes_indexes():
    db = FakeDB()
    runner = MigrationRunner(db)
    await runner.up()
    await runner.down(to=0)
    assert set(db["episodes"].indexes) == {"_id_"}


async def test_ensure_index_conflicts(caplog):
    coll = FakeCollection()
    idx = IndexModel([("year", ASCENDING)], name="year_1")
    assert await ensure_index(coll, idx) is True
    assert await ensure_index(coll, idx) is False  # той самий ключ → no-op
    with pytest.raises(MigrationError):  # та сама назва, інший ключ
        await ensure_index(coll, IndexModel([("published", ASCENDING)], name="year_1"))
    # другий текстовий індекс під іншою назвою → IndexOptionsConflict (85) → попередження
    await coll.create_indexes([IndexModel([("title", "text")], name="legacy_text")])
    with caplog.at_level(logging.WARNING, logger="app.migrations"):
        assert await ensure_index(coll, IndexModel([("title", "text"), ("show_title", "text")], name="text_title")) is False
    assert "IndexOptionsConflict" in caplog.text


# ====================================================================== перенесення даних (scripts/migrate.py)


def _source(n: int = 57, v1_every: int = 4) -> FakeCollection:
    src = FakeCollection()
    for i in range(n):
        d = {"_id": ObjectId(), **make_episode(i)}
        if i % v1_every == 0:  # «старі» документи схеми v1: без year і _schema_v
            del d["year"]
        src.docs.append(d)
    return src


def _cp(tmp_path, fp="fp"):
    return cli.Checkpoint(tmp_path / "cp.json", fp, "src", "dst")


async def test_copy_full_with_checkpoint_and_verify(tmp_path):
    src, dst = _source(), FakeCollection()
    cp = _cp(tmp_path)
    stats = await cli.copy_collection(src, dst, batch=10, checkpoint=cp)
    assert stats["read"] == stats["inserted"] == 57 and stats["invalid"] == 0
    assert len(dst.docs) == 57
    assert all(d["_schema_v"] == 2 and isinstance(d["year"], int) for d in dst.docs)  # upcast при копіюванні
    saved = json.loads((tmp_path / "cp.json").read_text())
    assert saved["done"] is True and saved["copied"] == 57

    res = await cli.verify_collections(src, dst, upto_id=cp.last_id)
    assert res["ok"] and res["sampled"] == 57

    # повторний --resume після завершення: нових документів немає → 0
    cp2 = _cp(tmp_path)
    assert cp2.load() and cp2.last_id == src.docs[-1]["_id"]
    assert (await cli.copy_collection(src, dst, batch=10, checkpoint=cp2))["read"] == 0
    # інкрементальна дозаливка нових документів джерела
    src.docs.append({"_id": ObjectId(), **make_episode(1000)})
    assert (await cli.copy_collection(src, dst, batch=10, checkpoint=cp2))["inserted"] == 1


async def test_copy_resume_after_limit(tmp_path):
    src, dst = _source(), FakeCollection()
    cp = _cp(tmp_path)
    s1 = await cli.copy_collection(src, dst, batch=7, limit=20, checkpoint=cp)
    assert s1["read"] == 20 and not cp.done
    partial = await cli.verify_collections(src, dst, upto_id=cp.last_id)
    assert partial["ok"] and partial["src_count"] == 20  # перевірка лише скопійованого діапазону

    cp2 = _cp(tmp_path)
    cp2.load()
    s2 = await cli.copy_collection(src, dst, batch=7, checkpoint=cp2)
    assert s2["read"] == 37 and cp2.copied == 57 and cp2.done
    assert len(dst.docs) == 57


async def test_copy_is_idempotent_without_checkpoint():
    src, dst = _source(), FakeCollection()
    await cli.copy_collection(src, dst, batch=50)
    again = await cli.copy_collection(src, dst, batch=50)
    assert again["inserted"] == 0 and again["duplicates"] == 57
    assert len(dst.docs) == 57


async def test_copy_skips_invalid_docs():
    src = _source(10)
    src.docs.append({"_id": ObjectId(), "episode_id": "broken"})
    dst = FakeCollection()
    stats = await cli.copy_collection(src, dst)
    assert stats["invalid"] == 1 and stats["inserted"] == 10


async def test_verify_detects_differences():
    src, dst = _source(20), FakeCollection()
    await cli.copy_collection(src, dst)
    dst.docs[0]["title"] = "зіпсовано"
    del dst.docs[1]
    res = await cli.verify_collections(src, dst, sample=100)
    assert not res["ok"] and not res["count_ok"]
    assert len(res["mismatched"]) == 1 and len(res["missing"]) == 1


def test_checkpoint_rejects_other_pair(tmp_path):
    cp = _cp(tmp_path, "aaa")
    cp.last_id = ObjectId()
    cp.save()
    with pytest.raises(SystemExit):
        _cp(tmp_path, "bbb").load()


def test_stable_hash_ignores_id_order_and_schema_version():
    d = make_episode(1)
    reordered = dict(reversed(list(d.items())))
    v1 = {k: v for k, v in d.items() if k != "year"}
    h = cli.stable_hash({"_id": ObjectId(), **d})
    assert h == cli.stable_hash(reordered) == cli.stable_hash({**v1, "_schema_v": 1})
    assert h != cli.stable_hash({**d, "title": "інша"})


def test_redact_and_fingerprint():
    assert cli.redact("mongodb://user:secret@h:27017/?x=1") == "mongodb://user:***@h:27017/?x=1"
    assert cli.redact("mongodb://h:27017") == "mongodb://h:27017"
    assert cli.fingerprint("a", "b", "c", "d") != cli.fingerprint("a", "b", "c", "e")


@pytest.mark.parametrize("name", ["dump.jsonl", "dump.jsonl.gz"])
async def test_export_import_roundtrip(tmp_path, name):
    src, dst = _source(30), FakeCollection()
    path = tmp_path / name
    assert (await cli.export_jsonl(src, path, limit=25))["written"] == 25
    st = await cli.import_jsonl(dst, path, batch=10)
    assert st["read"] == st["inserted"] == 25
    assert (await cli.import_jsonl(dst, path))["duplicates"] == 25  # повторний імпорт — no-op
    res = await cli.verify_collections(src, dst, upto_id=src.docs[24]["_id"])
    assert res["ok"]


def test_cli_parser():
    p = cli.build_parser()
    a = p.parse_args(["schema", "up", "--db", "x", "--to", "2", "--dry-run"])
    assert (a.action, a.db, a.to, a.dry_run) == ("up", "x", 2, True)
    a = p.parse_args(["copy", "--dst-uri", "mongodb://b", "--dst-db", "y", "--resume", "--verify", "--shard"])
    assert a.batch == 1000 and a.resume and a.verify and a.shard
    a = p.parse_args(["import", "--in", "f.jsonl"])
    assert a.input == "f.jsonl"


# ====================================================================== реальна MongoDB (опційно)

REAL_URI = os.environ.get("MIGRATE_TEST_URI", "mongodb://localhost:27017")
TEST_DB = "podcasts_migr_test"


def _mongo_reachable() -> bool:
    if os.environ.get("RUN_REAL_MIGRATION_TESTS") != "1":
        return False
    try:
        from pymongo import MongoClient

        MongoClient(REAL_URI, serverSelectionTimeoutMS=1500).admin.command("ping")
        return True
    except Exception:
        return False


real = pytest.mark.skipif(not _mongo_reachable(), reason="потрібні RUN_REAL_MIGRATION_TESTS=1 і доступна MongoDB")


@real
async def test_real_schema_up_down():
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(REAL_URI)
    try:
        await client.drop_database(TEST_DB)
        db = client[TEST_DB]
        runner = MigrationRunner(db)
        assert len(await runner.up()) == 4
        names = set(await db["episodes"].index_information())
        assert {m.document["name"] for m in SERVICE_INDEXES} <= names
        assert await runner.up() == []  # ідемпотентно
        await runner.down(to=0)
        assert set(await db["episodes"].index_information()) <= {"_id_", "show_id_hashed"}
        assert await runner.current_version() == 0
    finally:
        await client.drop_database(TEST_DB)
        client.close()


@real
async def test_real_copy_and_verify(tmp_path):
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(REAL_URI)
    src_db, dst_db = f"{TEST_DB}_src", f"{TEST_DB}_dst"
    try:
        for name in (src_db, dst_db):
            await client.drop_database(name)
        await client[src_db]["episodes"].insert_many([make_episode(i) for i in range(120)])
        await cli.prepare_target(client, dst_db)
        cp = cli.Checkpoint(tmp_path / "cp.json", "real", "src", "dst")
        stats = await cli.copy_collection(client[src_db]["episodes"], client[dst_db]["episodes"], batch=50, checkpoint=cp)
        assert stats["inserted"] == 120
        res = await cli.verify_collections(client[src_db]["episodes"], client[dst_db]["episodes"], upto_id=cp.last_id)
        assert res["ok"], res
    finally:
        for name in (src_db, dst_db):
            await client.drop_database(name)
        client.close()
