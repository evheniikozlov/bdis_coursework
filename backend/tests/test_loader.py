"""Генератор / завантажувач: відмовостійкість і відсутність втрат даних."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.config import settings
from app.loader import data_loader as dl
from app.loader.data_loader import DataLoader, GeneratorController, transform_for_cycle
from app.loader.reconciler import Reconciler
from app.loader.speed_controller import batch_size_for, clamp_speed
from tests.conftest import make_episode

N_LINES = 57


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(dl, "RETRY_START_SEC", 0.01)
    monkeypatch.setattr(dl, "RETRY_MAX_SEC", 0.02)


async def _run_loader(stubs, corpus, infinite=False, speed=5000) -> DataLoader:
    await stubs.redis.set_generator_speed(speed)
    loader = DataLoader(stubs.provider, stubs.commands, corpus_path=corpus, infinite=infinite)
    await asyncio.wait_for(loader.run(), 20)
    return loader


async def test_loads_all_lines_into_all_dbs(stubs, corpus_file):
    loader = await _run_loader(stubs, corpus_file)
    assert loader.complete and loader.error is None
    assert await stubs.mongo.total_count() == N_LINES
    assert await stubs.elastic.total_indexed() == N_LINES
    assert (await stubs.neo4j.total_nodes())["episodes"] == N_LINES
    # offset збережено в Redis
    assert await stubs.redis.get_json("loader:offset") == N_LINES
    assert await stubs.redis.get_json("loader:cycle") == 1


async def test_mongo_failures_are_retried_without_loss(stubs, corpus_file):
    stubs.mongo.fail_next = 5  # перші 5 спроб bulk insert падають
    loader = await _run_loader(stubs, corpus_file, speed=100)  # батч 10 → кілька батчів
    assert loader.error is None
    assert loader.retries == 5
    assert await stubs.mongo.total_count() == N_LINES  # нічого не загублено
    assert await stubs.elastic.total_indexed() == N_LINES
    assert loader.paused_reason is None


async def test_mongo_down_too_long_stops_without_advancing_offset(stubs, corpus_file, monkeypatch):
    monkeypatch.setattr(settings, "mongo_retry_max_sec", 0.1)
    stubs.mongo.down = True
    loader = await _run_loader(stubs, corpus_file)
    assert loader.error and "MongoDB" in loader.error
    assert loader.paused_reason
    assert loader.offset == 0
    assert await stubs.redis.get_json("loader:offset") in (None, 0)
    # MongoDB повернулась → новий старт з того ж місця, усе записано
    stubs.mongo.down = False
    loader2 = await _run_loader(stubs, corpus_file)
    assert loader2.error is None
    assert await stubs.mongo.total_count() == N_LINES


async def test_paused_reason_visible_during_retries(stubs, corpus_file, monkeypatch):
    monkeypatch.setattr(dl, "RETRY_START_SEC", 0.2)
    monkeypatch.setattr(dl, "RETRY_MAX_SEC", 0.2)
    stubs.mongo.down = True
    await stubs.redis.set_generator_speed(5000)
    loader = DataLoader(stubs.provider, stubs.commands, corpus_path=corpus_file, infinite=False)
    task = asyncio.create_task(loader.run())
    await asyncio.sleep(0.5)
    assert loader.running
    assert loader.paused_reason and loader.paused_reason.startswith("MongoDB недоступна, повтор #")
    stubs.mongo.down = False
    await asyncio.wait_for(task, 5)
    assert await stubs.mongo.total_count() == N_LINES


async def test_elastic_down_goes_to_outbox_then_reconciler_drains(stubs, corpus_file):
    stubs.elastic.down = True
    loader = await _run_loader(stubs, corpus_file)
    assert loader.error is None
    assert await stubs.mongo.total_count() == N_LINES  # генератор не зупинився
    assert len(stubs.elastic._docs) == 0
    assert await stubs.outbox.size("elastic") == N_LINES
    assert await stubs.outbox.size("neo4j") == 0

    rec = Reconciler(stubs.provider, stubs.outbox, stubs.commands)
    assert await rec.tick() == {}  # ES ще лежить — нічого не робимо, id лишаються
    assert await stubs.outbox.size("elastic") == N_LINES

    stubs.elastic.down = False
    drained = await rec.tick()
    assert drained == {"elastic": N_LINES}
    assert await stubs.outbox.size("elastic") == 0
    assert await stubs.elastic.total_indexed() == N_LINES


async def test_reconciler_deletes_ids_missing_in_mongo(stubs):
    await stubs.mongo.bulk_insert_episodes([make_episode(1)])
    await stubs.elastic.bulk_index_episodes([make_episode(1), make_episode(2)])
    await stubs.outbox.push("elastic", ["ep_0000001", "ep_0000002"])
    rec = Reconciler(stubs.provider, stubs.outbox, stubs.commands)
    await rec.tick()
    # ep_2 немає в MongoDB (видалено, поки ES лежав) → видалено і з ES
    assert set(stubs.elastic._docs) == {"ep_0000001"}


async def test_outbox_overflow_sets_needs_resync_and_resync_repairs(stubs, corpus_file):
    stubs.outbox.max_size = 20
    stubs.neo4j.down = True
    await _run_loader(stubs, corpus_file, speed=100)
    assert stubs.outbox.needs_resync["neo4j"] is True
    assert await stubs.outbox.size("neo4j") <= 30  # після переповнення id більше не додаються
    assert stubs.outbox.needs_resync["elastic"] is False

    stubs.neo4j.down = False
    rec = Reconciler(stubs.provider, stubs.outbox, stubs.commands)
    await rec.tick()  # бачить needs_resync + здорову БД → запускає resync
    for _ in range(100):
        if not rec.resync_running("neo4j"):
            break
        await asyncio.sleep(0.01)
    st = rec.resync_status["neo4j"]
    assert st["error"] is None and st["done"] == N_LINES and st["total"] == N_LINES
    assert stubs.outbox.needs_resync["neo4j"] is False
    assert await stubs.outbox.size("neo4j") == 0
    assert (await stubs.neo4j.total_nodes())["episodes"] == N_LINES


async def test_redis_down_outbox_uses_memory(stubs):
    stubs.redis.down = True
    assert await stubs.outbox.push("elastic", ["a", "b"]) == 2
    assert await stubs.outbox.pop("elastic", 5) == ["a", "b"]


async def test_infinite_mode_cycles_with_suffix(stubs, corpus_file):
    await stubs.redis.set_generator_speed(5000)
    loader = DataLoader(stubs.provider, stubs.commands, corpus_path=corpus_file, infinite=True)
    task = asyncio.create_task(loader.run())
    for _ in range(200):
        if await stubs.mongo.total_count() >= N_LINES * 2 + 5:
            break
        await asyncio.sleep(0.02)
    loader.stop()
    await asyncio.wait_for(task, 5)
    assert loader.cycle >= 3
    docs = stubs.mongo._episodes
    assert "ep_0000001_g2" in docs
    g2 = docs["ep_0000001_g2"]
    assert g2["year"] == 2023 and g2["published"] == "2023-07-04"
    assert len(g2["transcript"]) <= settings.generator_lite_transcript_chars


def test_transform_for_cycle():
    d = make_episode(5)  # 2024-02-29
    assert transform_for_cycle(d, 1) is d
    t = transform_for_cycle(d, 2, lite_chars=100)
    assert t["episode_id"] == "ep_0000005_g2"
    assert t["published"] == "2023-02-28" and t["year"] == 2023  # не існує 29 лютого 2023
    assert len(t["transcript"]) == 100
    assert d["episode_id"] == "ep_0000005"  # оригінал не змінено
    t5 = transform_for_cycle(d, 5, lite_chars=100)
    assert t5["published"] == "2020-02-29" and t5["year"] == 2020
    assert transform_for_cycle(d, 11, lite_chars=100)["year"] == 2024  # зсув (n-1) mod 10


async def test_resume_from_saved_offset(stubs, corpus_file):
    await stubs.redis.set_json("loader:offset", 50)
    await stubs.redis.set_json("loader:cycle", 1)
    loader = await _run_loader(stubs, corpus_file)
    assert await stubs.mongo.total_count() == N_LINES - 50
    assert loader.offset == N_LINES


async def test_resume_with_byte_offset(stubs, corpus_file):
    with open(corpus_file, "rb") as f:
        for _ in range(10):
            f.readline()
        pos = f.tell()
    await stubs.redis.set_json("loader:offset", 10)
    await stubs.redis.set_json("loader:byte_offset", pos)
    await _run_loader(stubs, corpus_file)
    assert await stubs.mongo.total_count() == N_LINES - 10
    assert "ep_0000010" in stubs.mongo._episodes and "ep_0000009" not in stubs.mongo._episodes


def test_speed_clamp_and_batch():
    assert clamp_speed(1) == settings.generator_min_speed == 10
    assert clamp_speed(10**6) == settings.generator_max_speed == 5000
    # 4 батчі/с (BATCHES_PER_SEC): менше fsync-ів на документ
    assert batch_size_for(10) == 2
    assert batch_size_for(500) == 125
    assert batch_size_for(5000) == 500


async def test_speed_change_applies_quickly(stubs, tmp_path):
    p = tmp_path / "big.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for i in range(3000):
            f.write(json.dumps(make_episode(i), ensure_ascii=False) + "\n")
    ctl = GeneratorController(stubs.provider, stubs.commands, stubs.outbox)
    await ctl.set_speed(10)
    await ctl.start(corpus_path=str(p))
    await asyncio.sleep(0.5)
    slow = await stubs.mongo.total_count()
    assert slow <= 10
    await ctl.set_speed(5000)
    await asyncio.sleep(1.0)
    fast = await stubs.mongo.total_count()
    assert fast - slow > 1000  # нова швидкість діє одразу, без очікування "кожні N батчів"
    status = ctl.status()
    assert status["running"] is True and status["speed"] == 5000
    await ctl.stop()
    assert ctl.status()["running"] is False
