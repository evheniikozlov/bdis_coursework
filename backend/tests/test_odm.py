"""ODM (app.core.odm): мапінг, upcasting, проєкції, targeted-фільтри, Repository.

Без реальної БД: мінімальний in-memory фейк motor-колекції нижче (його ж
використовує test_migrations.py).
"""

from __future__ import annotations

import copy
import random
from types import SimpleNamespace
from typing import Any

import pytest
from bson import ObjectId
from pymongo import IndexModel
from pymongo.errors import BulkWriteError, OperationFailure

from app.core.odm import SCHEMA_FIELD, Document, EpisodeDocument, Repository
from app.models.episode import EpisodeListItem
from tests.conftest import make_episode

# ====================================================================== фейк motor


def _get(doc: dict, path: str) -> Any:
    cur: Any = doc
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def matches(doc: dict, flt: dict) -> bool:
    for k, cond in (flt or {}).items():
        val = _get(doc, k)
        if isinstance(cond, dict) and cond and all(op.startswith("$") for op in cond):
            for op, arg in cond.items():
                if val is None and op in ("$gt", "$gte", "$lt", "$lte"):
                    return False
                ok = {
                    "$gt": lambda: val > arg,
                    "$gte": lambda: val >= arg,
                    "$lt": lambda: val < arg,
                    "$lte": lambda: val <= arg,
                    "$in": lambda: (set(val) & set(arg)) if isinstance(val, list) else val in arg,
                    "$ne": lambda: val != arg,
                }[op]()
                if not ok:
                    return False
        elif isinstance(val, list) and not isinstance(cond, list):
            if cond not in val:
                return False
        elif val != cond:
            return False
    return True


def project(doc: dict, proj: dict | None) -> dict:
    doc = copy.deepcopy(doc)
    if not proj:
        return doc
    include = {k for k, v in proj.items() if v and k != "_id"}
    if include:
        out = {k: doc[k] for k in include if k in doc}
        if proj.get("_id", 1) and "_id" in doc:
            out["_id"] = doc["_id"]
        return out
    for k, v in proj.items():
        if not v:
            doc.pop(k, None)
    return doc


class FakeCursor:
    def __init__(self, docs: list[dict]) -> None:
        self._docs = docs
        self._skip = 0
        self._limit = 0

    def sort(self, spec, direction=None):
        if isinstance(spec, str):
            spec = [(spec, direction or 1)]
        for field, d in reversed(list(spec)):
            self._docs.sort(key=lambda x: (_get(x, field) is None, _get(x, field)), reverse=d == -1)
        return self

    def skip(self, n: int):
        self._skip = n
        return self

    def limit(self, n: int):
        self._limit = n
        return self

    def _result(self) -> list[dict]:
        docs = self._docs[self._skip :]
        return docs[: self._limit] if self._limit else docs

    async def to_list(self, length=None):
        docs = self._result()
        return docs[:length] if length else docs

    def __aiter__(self):
        async def gen():
            for d in self._result():
                yield d

        return gen()


class FakeCollection:
    """Підмножина API motor-колекції, яку використовують ODM і міграції."""

    def __init__(self, name: str = "episodes", unique: tuple[str, ...] | None = ("show_id", "episode_id")) -> None:
        self.name = name
        self.unique = unique
        self.docs: list[dict] = []
        self.indexes: dict[str, dict] = {"_id_": {"key": [("_id", 1)], "v": 2}}
        self.calls: list[tuple] = []

    # ---- читання
    async def find_one(self, flt=None, projection=None):
        for d in self.docs:
            if matches(d, flt or {}):
                return project(d, projection)
        return None

    def find(self, flt=None, projection=None, sort=None, batch_size=None):
        cur = FakeCursor([project(d, projection) for d in self.docs if matches(d, flt or {})])
        return cur.sort(sort) if sort else cur

    async def count_documents(self, flt, limit=None):
        n = sum(1 for d in self.docs if matches(d, flt))
        return min(n, limit) if limit else n

    def aggregate(self, pipeline):
        docs = [copy.deepcopy(d) for d in self.docs]
        for stage in pipeline:
            if "$match" in stage:
                docs = [d for d in docs if matches(d, stage["$match"])]
            elif "$sample" in stage:
                docs = random.sample(docs, min(stage["$sample"]["size"], len(docs)))
        return FakeCursor(docs)

    # ---- запис
    def _dup(self, doc: dict) -> bool:
        for d in self.docs:
            if d.get("_id") == doc["_id"]:
                return True
            if self.unique and all(d.get(f) == doc.get(f) for f in self.unique):
                return True
        return False

    async def insert_one(self, doc):
        await self.insert_many([doc])
        return SimpleNamespace(inserted_id=doc["_id"])

    async def insert_many(self, docs, ordered=True):
        inserted, errors = [], []
        for i, doc in enumerate(docs):
            doc.setdefault("_id", ObjectId())
            if self._dup(doc):
                errors.append({"index": i, "code": 11000, "errmsg": "E11000 duplicate key error"})
                if ordered:
                    break
                continue
            self.docs.append(copy.deepcopy(doc))
            inserted.append(doc["_id"])
        if errors:
            raise BulkWriteError({"writeErrors": errors, "nInserted": len(inserted), "writeConcernErrors": []})
        return SimpleNamespace(inserted_ids=inserted)

    async def replace_one(self, flt, doc, upsert=False):
        for i, d in enumerate(self.docs):
            if matches(d, flt):
                new = copy.deepcopy(doc)
                new["_id"] = d["_id"]
                self.docs[i] = new
                return SimpleNamespace(matched_count=1, upserted_id=None)
        if not upsert:
            return SimpleNamespace(matched_count=0, upserted_id=None)
        new = copy.deepcopy(doc)
        new.setdefault("_id", ObjectId())
        self.docs.append(new)
        return SimpleNamespace(matched_count=0, upserted_id=new["_id"])

    async def delete_one(self, flt):
        for i, d in enumerate(self.docs):
            if matches(d, flt):
                del self.docs[i]
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    # ---- індекси (формат index_information() як у сервера)
    async def index_information(self):
        return copy.deepcopy(self.indexes)

    async def create_indexes(self, models: list[IndexModel]):
        for m in models:
            spec = dict(m.document)
            name = spec.pop("name")
            key = list(spec.pop("key").items())
            self.calls.append(("create_index", name))
            if any(v == "text" for _, v in key):
                if any("weights" in i for i in self.indexes.values()):
                    raise OperationFailure("An equivalent index already exists", code=85,
                                           details={"errmsg": "IndexOptionsConflict: text index exists"})
                spec.setdefault("weights", {f: 1 for f, v in key if v == "text"})
                key = [("_fts", "text"), ("_ftsx", 1)]
            self.indexes[name] = {"key": key, "v": 2, **spec}
        return [m.document["name"] for m in models]

    async def drop_index(self, name: str):
        self.calls.append(("drop_index", name))
        if name not in self.indexes:
            raise OperationFailure("index not found", code=27)
        del self.indexes[name]


class FakeDB:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self.collections:
            self.collections[name] = FakeCollection(name, unique=("show_id", "episode_id") if name == "episodes" else None)
        return self.collections[name]


# ====================================================================== мапінг


def test_roundtrip_strips_id_and_marks_version():
    raw = {"_id": ObjectId(), **make_episode(1)}
    m = EpisodeDocument.from_mongo(raw)
    assert m.episode_id == "ep_0000001" and m.year == 2024
    out = m.to_mongo()
    assert "_id" not in out
    assert out[SCHEMA_FIELD] == EpisodeDocument.__schema_version__ == 2
    assert "format" not in out  # exclude_none за замовчуванням
    assert EpisodeDocument.from_mongo(out) == m
    assert "format" in m.to_mongo(exclude_none=False)


def test_extra_fields_preserved():
    m = EpisodeDocument.from_mongo({**make_episode(2), "crawler_source": "rss"})
    assert m.to_mongo()["crawler_source"] == "rss"


def test_upcaster_v1_to_v2_derives_year():
    v1 = make_episode(3)
    del v1["year"]  # v1: без year і без _schema_v
    m = EpisodeDocument.from_mongo(v1)
    assert m.year == int(v1["published"][:4])
    # явний year не перетирається
    assert EpisodeDocument.from_mongo({**make_episode(4), "year": 1999, SCHEMA_FIELD: 1}).year == 1999


def test_newer_schema_rejected():
    with pytest.raises(ValueError):
        EpisodeDocument.from_mongo({**make_episode(5), SCHEMA_FIELD: 99})


def test_upcaster_registry_is_per_class():
    class Thing(Document):
        __collection__ = "things"
        __id_fields__ = ("k",)
        __schema_version__ = 3
        k: str
        a: int = 0
        b: int = 0

    @Thing.upcaster(from_version=1)
    def _a(doc):
        doc["a"] = 1
        return doc

    @Thing.upcaster(from_version=2)
    def _b(doc):
        doc["b"] = doc["a"] + 1
        return doc

    assert Thing.from_mongo({"k": "x"}).model_dump() == {"k": "x", "a": 1, "b": 2}
    assert set(EpisodeDocument.__upcasters__) == {1}
    assert Document.__upcasters__ == {}
    with pytest.raises(ValueError):
        Thing.upcaster(from_version=3)


def test_shard_key_must_be_part_of_natural_key():
    with pytest.raises(TypeError):

        class Bad(Document):
            __id_fields__ = ("episode_id",)
            __shard_key__ = "show_id"
            episode_id: str


def test_projection_from_list_model_excludes_heavy_fields():
    proj = EpisodeDocument.projection(EpisodeListItem)
    assert proj["_id"] == 0 and proj[SCHEMA_FIELD] == 1
    assert set(EpisodeListItem.model_fields) <= set(proj)
    assert "transcript" not in proj and "description" not in proj
    assert EpisodeDocument.projection(["title"]) == {"_id": 0, "title": 1, SCHEMA_FIELD: 1}


def test_key_filter_includes_shard_key_first():
    m = EpisodeDocument.from_mongo(make_episode(6))
    kf = m.key_filter()
    assert kf == {"show_id": m.show_id, "episode_id": m.episode_id}
    assert next(iter(kf)) == "show_id"
    with pytest.raises(ValueError):
        EpisodeDocument.make_key_filter(title="x")


# ====================================================================== Repository


@pytest.fixture
def repo():
    return Repository(EpisodeDocument, FakeCollection())


async def test_insert_many_idempotent(repo):
    items = [EpisodeDocument.from_mongo(make_episode(i)) for i in range(10)]
    assert await repo.insert_many(items[:6]) == 6
    assert await repo.insert_many(items) == 4  # 6 дублікатів пропущено
    assert await repo.insert_many(items) == 0
    assert await repo.count() == 10
    assert await repo.insert_many([]) == 0
    assert all(d[SCHEMA_FIELD] == 2 for d in repo.collection.docs)


async def test_insert_many_reraises_non_duplicate_errors(repo):
    async def boom(docs, ordered=False):
        raise BulkWriteError({"writeErrors": [{"index": 0, "code": 121, "errmsg": "validation"}], "nInserted": 0})

    repo.collection.insert_many = boom
    with pytest.raises(BulkWriteError):
        await repo.insert_many([EpisodeDocument.from_mongo(make_episode(1))])


async def test_get_find_count_delete(repo):
    await repo.insert_many([EpisodeDocument.from_mongo(make_episode(i)) for i in range(20)])
    e = make_episode(7)
    got = await repo.get(show_id=e["show_id"], episode_id=e["episode_id"])
    assert got is not None and got.title == e["title"] and got.transcript
    assert await repo.get(show_id="nope", episode_id="nope") is None

    show = "show_0003"
    full = await repo.find({"show_id": show}, sort=[("duration_sec", -1)], limit=0)
    assert [x.duration_sec for x in full] == sorted((x.duration_sec for x in full), reverse=True)
    assert all(isinstance(x, EpisodeDocument) for x in full)

    page = await repo.find({}, projection_model=EpisodeListItem, sort=[("episode_id", 1)], skip=5, limit=3)
    assert [x.episode_id for x in page] == ["ep_0000005", "ep_0000006", "ep_0000007"]
    assert all(type(x) is EpisodeListItem for x in page)

    assert await repo.count({"show_id": show}) == len(full)
    assert await repo.count({}, limit=5) == 5
    assert await repo.delete(show_id=e["show_id"], episode_id=e["episode_id"]) == 1
    assert await repo.delete(show_id=e["show_id"], episode_id=e["episode_id"]) == 0
    assert await repo.count() == 19


async def test_find_with_projection_upcasts_old_docs(repo):
    old = make_episode(1)
    del old["year"]
    repo.collection.docs.append({"_id": ObjectId(), **old})
    [item] = await repo.find({}, projection_model=EpisodeListItem)
    assert item.episode_id == old["episode_id"]
    [full] = await repo.find({})
    assert full.year == 2024


async def test_upsert_by_natural_key(repo):
    m = EpisodeDocument.from_mongo(make_episode(1))
    assert await repo.upsert(m) is True
    m2 = m.model_copy(update={"title": "Нова назва"})
    assert await repo.upsert(m2) is False
    assert await repo.count() == 1
    assert (await repo.get(**m.key_filter())).title == "Нова назва"
