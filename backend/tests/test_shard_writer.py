"""Черга запису перед MongoDB по шардах і backpressure генератора (без Docker).

Перевіряємо логіку ShardedWriter на фейкових MongoDB/Redis/моніторі шард:
  * хеш show_id збігається з MongoDB ($toHashedIndexKey) — еталонні пари з кластера;
  * батч розкладається по шардах; недоступна шарда не гальмує інші;
  * документи мертвої шарди — у її черзі, після повернення — дозаписуються + fanout;
  * переповнення → пауза генератора (blocked) → дії адміністратора clear / disk / redistribute;
  * Redis недоступний → черга в пам'яті, graceful shutdown → на диск;
  * читання: фільтр лише живих шард;
  * AIMD-backpressure: повільний запис зменшує швидкість, швидкий — повертає.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.core.shard_map import ShardMap, hashed_key
from app.loader.shard_writer import MODE_DISK, MODE_QUEUE, MODE_REDISTRIBUTE, ShardedWriter
from app.loader.speed_controller import SpeedController

# пари (show_id, $toHashedIndexKey) — отримані на живому кластері MongoDB 7
REFERENCE = {
    "show_00001": -662605758538526756,
    "show_00042": 7178638060508534149,
    "": 2049396243249673340,
    "show_0001": -1589824773969473734,
    "show_0002": -6362597628231242108,
}

T = 3074457345618258602  # межі 3 чанків, як у кластері
CHUNKS = [
    {"min": -(2**63), "shard": "s3"},
    {"min": -T, "shard": "s1"},
    {"min": T, "shard": "s2"},
]


def test_hashed_key_matches_mongodb():
    for s, h in REFERENCE.items():
        assert hashed_key(s) == h


def test_shard_map_lookup_and_group():
    m = ShardMap()
    m.load(CHUNKS, ["s1", "s2", "s3"])
    assert m.shards == ["s1", "s2", "s3"]
    for show in ("show_0001", "show_0002", "show_00042"):
        h = hashed_key(show)
        want = "s3" if h < -T else ("s1" if h < T else "s2")
        assert m.shard_for(show) == want
    docs = [{"show_id": f"show_{i:04d}", "episode_id": f"e{i}"} for i in range(60)]
    groups = m.group(docs)
    assert sum(len(v) for v in groups.values()) == 60
    assert set(groups) == {"s1", "s2", "s3"}
    assert m.shows_on({"s1"}) == sorted(s for s, sh in m.shows.items() if sh == "s1")


# ------------------------------------------------------------------- фейки


class FakeHealth:
    def __init__(self):
        self.down: set[str] = set()

    def start(self):
        pass

    def close(self):
        pass

    def state(self, s):
        return "down" if s in self.down else "up"

    def writable(self, s):
        return s not in self.down

    def readable(self, s):
        return s not in self.down


class FakeMongo:
    supports_routing = True

    def __init__(self, health: FakeHealth, smap_ref):
        self.health = health
        self.smap_ref = smap_ref
        self.stored: dict[str, dict] = {}
        self.spill: dict[str, dict[str, dict]] = {}
        self.read_guard = None
        self.unavailable_shards = None
        self.spill_active = False

    async def load_chunk_map(self):
        return CHUNKS, ["s1", "s2", "s3"]

    async def distinct_shows(self):
        return []

    async def insert_routed(self, docs):
        shard = self.smap_ref().shard_for(docs[0]["show_id"])
        if shard in self.health.down:
            raise TimeoutError("shard down")
        for d in docs:
            self.stored[d["episode_id"]] = d
        return len(docs)

    async def ensure_spill_dbs(self, shards):
        pass

    async def spill_insert(self, live, docs, target):
        if live in self.health.down:
            raise TimeoutError
        for d in docs:
            self.spill.setdefault(live, {})[d["episode_id"]] = {**d, "_target": target}
        return len(docs)

    async def spill_take(self, live, target, n):
        out = [dict(d) for d in self.spill.get(live, {}).values() if d["_target"] == target][:n]
        for d in out:
            d.pop("_target")
        return out

    async def spill_delete(self, live, ids):
        for i in ids:
            self.spill.get(live, {}).pop(i, None)
        return len(ids)

    async def spill_counts(self, live):
        out: dict[str, int] = {}
        for d in self.spill.get(live, {}).values():
            out[d["_target"]] = out.get(d["_target"], 0) + 1
        return out

    async def drop_spill(self):
        self.spill.clear()


class FakeRedis:
    def __init__(self):
        self.lists: dict[str, list[str]] = {}
        self.kv: dict[str, object] = {}
        self.down = False

    def _check(self):
        if self.down:
            raise ConnectionError("redis down")

    async def queue_push(self, key, items):
        self._check()
        self.lists.setdefault(key, []).extend(items)
        return len(self.lists[key])

    async def queue_peek(self, key, n):
        self._check()
        return self.lists.get(key, [])[:n]

    async def queue_drop_head(self, key, n):
        self._check()
        self.lists[key] = self.lists.get(key, [])[n:]

    async def queue_size(self, key):
        self._check()
        return len(self.lists.get(key, []))

    async def delete_keys(self, *keys):
        for k in keys:
            self.lists.pop(k, None)
            self.kv.pop(k, None)
        return len(keys)

    async def get_json(self, key):
        self._check()
        return self.kv.get(key)

    async def set_json(self, key, value, ttl=None):
        self._check()
        self.kv[key] = json.loads(json.dumps(value))


class FakeProvider:
    def __init__(self, mongo, redis):
        self._m, self._r = mongo, redis

    async def mongo(self):
        return self._m

    async def redis(self):
        if self._r.down:
            raise ConnectionError
        return self._r


@pytest.fixture
def env(tmp_path):
    health = FakeHealth()
    holder = {}
    mongo = FakeMongo(health, lambda: holder["w"].map)
    redis = FakeRedis()
    fanned: list[str] = []

    async def fanout(docs):
        fanned.extend(d["episode_id"] for d in docs)

    w = ShardedWriter(FakeProvider(mongo, redis), fanout=fanout, health=health, spool_dir=tmp_path)
    holder["w"] = w
    return w, mongo, redis, health, fanned


def _docs(n, start=0):
    return [{"episode_id": f"ep{i}", "show_id": f"show_{i % 40:04d}", "title": "t"} for i in range(start, start + n)]


async def _drain_all(w, rounds=50):
    for _ in range(rounds):
        for st in list(w._shards.values()):
            await w._drain_shard(st)
        if all(st.backlog == 0 for st in w._shards.values()):
            for st in list(w._shards.values()):  # ще один тік: завершення режиму disk/redistribute
                await w._drain_shard(st)
            return


# ------------------------------------------------------------------- тести


async def test_dead_shard_does_not_slow_others(env):
    w, mongo, redis, health, _ = env
    assert await w.ensure_ready()
    health.down.add("s3")
    batch = _docs(300)
    written = await w.write(batch)
    on_s3 = [d for d in batch if w.map.shard_for(d["show_id"]) == "s3"]
    assert on_s3 and len(written) == 300 - len(on_s3)
    assert all(w.map.shard_for(d["show_id"]) != "s3" for d in written)
    assert w.shard("s3").redis_n == len(on_s3)
    assert len(redis.lists["mongoq:s3"]) == len(on_s3)
    assert w.blocked() is None


async def test_queue_drains_when_shard_returns(env):
    w, mongo, redis, health, fanned = env
    await w.ensure_ready()
    health.down.add("s3")
    batch = _docs(300)
    written = await w.write(batch)
    q = w.shard("s3").redis_n
    # поки шарда лежить — дозапис не відбувається
    await _drain_all(w, rounds=2)
    assert w.shard("s3").redis_n == q
    health.down.clear()
    await _drain_all(w)
    assert w.shard("s3").backlog == 0
    assert set(mongo.stored) == {d["episode_id"] for d in batch}
    # дозаписані документи проіндексовані (fanout) — рівно ті, що були в черзі
    assert len(fanned) == q and not set(fanned) & {d["episode_id"] for d in written}


async def test_fifo_new_docs_follow_queue_until_empty(env):
    w, mongo, redis, health, _ = env
    await w.ensure_ready()
    health.down.add("s3")
    await w.write(_docs(100))
    health.down.clear()
    # шарда повернулась, але черга ще не порожня — нові документи шарди теж у хвіст черги
    batch2 = _docs(100, start=1000)
    written = await w.write(batch2)
    assert all(w.map.shard_for(d["show_id"]) != "s3" for d in written)
    await _drain_all(w)
    assert {d["episode_id"] for d in batch2} <= set(mongo.stored)


async def test_overflow_blocks_and_clear_action(env):
    w, mongo, redis, health, _ = env
    await w.ensure_ready()
    await w.set_limit(100)
    health.down.add("s3")
    for i in range(5):
        await w.write(_docs(200, start=i * 200))
    st = w.shard("s3")
    assert st.overflow and "s3" in w.blocked()
    res = await w.action("s3", "clear")
    assert res["dropped"] > 0 and st.queue_n == 0
    assert not st.overflow and w.blocked() is None and st.dropped_total == res["dropped"]


async def test_slow_but_alive_shard_pauses_generator_instead_of_filling_queue(env):
    """Шарда доступна, але з великою чергою (повільна) → пауза генератора, без сповіщення про
    переповнення; після дозапису пауза знімається."""
    w, mongo, redis, health, _ = env
    await w.ensure_ready()
    await w.set_limit(100)
    health.down.add("s3")
    await w.write(_docs(240))                       # ~80 документів s3 у черзі: > 50 % ліміту, < ліміту
    st = w.shard("s3")
    assert not st.overflow and 50 < st.queue_n < 100
    assert w.blocked() is None                       # шарда недоступна — черга для того і є
    health.down.clear()                              # шарда жива, але черга ще не дозаписана
    reason = w.blocked()
    assert reason and "не встигає" in reason and "переповнена" not in reason
    await _drain_all(w)
    assert st.queue_n == 0 and w.blocked() is None


async def test_disk_action_then_drain(env, tmp_path):
    w, mongo, redis, health, fanned = env
    await w.ensure_ready()
    await w.set_limit(100)
    health.down.add("s3")
    await w.write(_docs(400))
    assert w.blocked()
    res = await w.action("s3", "disk")
    st = w.shard("s3")
    assert st.mode == MODE_DISK and res["moved_to_disk"] > 0 and st.redis_n == 0
    assert w.blocked() is None
    path = tmp_path / "mongoq_s3.jsonl"
    assert path.exists() and len(path.read_text().splitlines()) == res["moved_to_disk"]
    # далі нові документи шарди — одразу на диск
    await w.write(_docs(200, start=5000))
    assert st.disk_n > res["moved_to_disk"]
    health.down.clear()
    await _drain_all(w)
    assert st.backlog == 0 and st.mode == MODE_QUEUE and not path.exists()
    assert {f"ep{i}" for i in range(400)} <= set(mongo.stored)


async def test_redistribute_action(env):
    w, mongo, redis, health, fanned = env
    await w.ensure_ready()
    await w.set_limit(100)
    health.down.add("s3")
    await w.write(_docs(400))
    queued = w.shard("s3").queue_n
    res = await w.action("s3", "redistribute")
    assert set(res["redistribute_to"]) == {"s1", "s2"}
    for _ in range(20):  # фонове перенесення черги на живі шарди
        await asyncio.sleep(0)
    st = w.shard("s3")
    assert st.mode == MODE_REDISTRIBUTE and st.queue_n == 0 and st.spill_n == queued
    # перерозподіл між ДВОМА іншими шардами
    assert mongo.spill.get("s1") and mongo.spill.get("s2")
    # нові документи мертвої шарди — одразу на живі шарди (і повертаються для fanout)
    batch = _docs(200, start=9000)
    written = await w.write(batch)
    assert len(written) == 200
    health.down.clear()
    await _drain_all(w)
    assert st.backlog == 0 and st.mode == MODE_QUEUE
    assert not any(mongo.spill.values())
    assert {d["episode_id"] for d in batch} <= set(mongo.stored)


async def test_redis_down_memory_queue_and_graceful_shutdown(env, tmp_path):
    w, mongo, redis, health, _ = env
    await w.ensure_ready()
    health.down.add("s3")
    redis.down = True
    await w.write(_docs(300))
    st = w.shard("s3")
    assert st.mem and st.redis_n == 0
    n = len(st.mem)
    await w.stop()  # graceful shutdown: пам'ять → диск
    assert not st.mem and st.mode == MODE_DISK
    assert len((tmp_path / "mongoq_s3.jsonl").read_text().splitlines()) == n


async def test_read_filter_excludes_dead_shard(env):
    w, mongo, redis, health, _ = env
    await w.ensure_ready()
    w.map.remember_shows(f"show_{i:04d}" for i in range(40))
    assert w.read_filter() is None
    health.down.add("s2")
    f = w.read_filter()
    assert f is not None
    assert all(w.map.shard_for(s) != "s2" for s in f["show_id"]["$in"])
    assert w.unreadable_shards() == ["s2"]


def test_backpressure_aimd(monkeypatch):
    sc = SpeedController(provider=None)
    sc.set_local(1000)
    sc.slo_ms = 100
    clock = [0.0]
    monkeypatch.setattr("app.loader.speed_controller.time.monotonic", lambda: clock[0])
    for _ in range(4):
        sc.observe(400)
        clock[0] += 1.1
    assert sc.effective < 1000 and sc.bp_status()["active"] and sc.bp_reason
    low = sc.effective
    assert sc.batch_size < 1000 // 4
    for _ in range(40):
        sc.observe(20)
        clock[0] += 1.1
    assert sc.effective == 1000 and not sc.bp_status()["active"] and sc.effective > low
