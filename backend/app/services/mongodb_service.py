"""MongoDB сервіс — реалізує Женя.

Використовує motor (async MongoDB driver).
Підключення до шардованого + реплікованого кластера через ДВА роутери mongos
(MONGO_URI=mongodb://mongos-1:27017,mongos-2:27017/?retryWrites=true): драйвер
сам перемикається на живий роутер, retryWrites повторює запис один раз при
перевиборах PRIMARY.

Ключові рішення:
  * Ключ шардування — {show_id: "hashed"} (рівномірний розподіл по 3 шардах).
  * Унікальність епізоду — унікальний індекс {show_id: 1, episode_id: 1}.
    Унікальний індекс лише по episode_id на колекції, шардованій по hashed
    show_id, MongoDB не дозволяє (індекс має містити ключ шардування як
    префікс). Епізод завжди належить одному шоу, тож це еквівалентно
    унікальності episode_id. Для пошуку за id є звичайний індекс episode_id_1.
  * Ідемпотентний bulk insert: insert_many(ordered=False), ігноруються ЛИШЕ
    помилки дубліката ключа (11000). Будь-яка інша помилка (NotPrimary,
    AutoReconnect, ServerSelectionTimeout, writeConcernError) пробрасується —
    завантажувач повторить батч, а вже вставлені документи дадуть 11000.
  * Write concern: w=majority + j=true — запис підтверджено більшістю реплік
    шарди, тож переживає втрату будь-якого одного сервера.
  * drop_all: drop колекції + повторне shardCollection + індекси (O(1) замість
    delete_many по мільйонах документів); колекція лишається шардованою.
"""

from __future__ import annotations

import asyncio

import logging
import math
import re
import time
from contextlib import contextmanager
from typing import Any, AsyncIterator

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ASCENDING, DESCENDING, TEXT, IndexModel, ReturnDocument
from pymongo.errors import BulkWriteError, ExecutionTimeout, OperationFailure
from pymongo.read_preferences import (
    Nearest,
    Primary,
    PrimaryPreferred,
    Secondary,
    SecondaryPreferred,
)

from app.config import settings
from app.core.errors import ComponentUnavailable
from app.models.common import PaginatedResponse
from app.models.episode import Episode, EpisodeCard, EpisodeCreate, EpisodeListItem
from app.models.search import SearchHit, SearchRequest, SearchResponse
from app.models.show import ShowDetail
from app.services.base import MongoServiceBase

log = logging.getLogger(__name__)

DUPLICATE_KEY = 11000
SHARD_KEY = {"show_id": "hashed"}
COLLECTION = "episodes"

# Індекси колекції episodes. ПОВИННІ збігатися з EPISODE_INDEXES у
# docker/mongo/init-cluster.js (інакше createIndexes -> IndexOptionsConflict).
# show_id_hashed — індекс ключа шардування (потрібен, щоб shardCollection
# спрацював навіть на непорожній колекції).
INDEXES = [
    IndexModel([("show_id", "hashed")], name="show_id_hashed"),
    IndexModel(
        [("show_id", ASCENDING), ("episode_id", ASCENDING)],
        name="show_id_1_episode_id_1",
        unique=True,
    ),
    IndexModel([("episode_id", ASCENDING)], name="episode_id_1"),
    IndexModel([("show_id", ASCENDING)], name="show_id_1"),
    IndexModel([("topics", ASCENDING)], name="topics_1"),
    IndexModel([("year", ASCENDING)], name="year_1"),
    IndexModel([("duration_sec", ASCENDING)], name="duration_sec_1"),
    # Складені індекси каталогу за правилом ESR (Equality → Sort → Range): рівність
    # (тема/рік), сортування за датою, діапазон тривалості. Без сортування в індексі
    # кожна шарда сортувала б десятки тисяч документів у пам'яті (SORT stage); без
    # duration_sec наприкінці діапазон перевірявся б після читання документа з диска
    # (на 1,5 млн документів — до 3,9 с). Міграції 0002 → 0004.
    IndexModel([("topics", ASCENDING), ("published", DESCENDING), ("duration_sec", ASCENDING)],
               name="topics_1_published_-1_duration_sec_1"),
    IndexModel([("year", ASCENDING), ("published", DESCENDING), ("duration_sec", ASCENDING)],
               name="year_1_published_-1_duration_sec_1"),
    IndexModel([("published", DESCENDING), ("duration_sec", ASCENDING)], name="published_-1_duration_sec_1"),
    # Текстовий (інвертований) індекс MongoDB для деградованого пошуку без ES:
    # $text використовує індекс (стемінг english), а не повний скан колекції,
    # як $regex — на 100k+ документів regex упирався в maxTimeMS → 503.
    # Лише короткі поля: варіант з description (~80 слів) важив 180 МБ і різав
    # запис з 475 до 390 док/с; title+show_title — 9 МБ і 500 док/с.
    IndexModel(
        [("title", TEXT), ("show_title", TEXT)],
        name="text_title",
        weights={"title": 3, "show_title": 1},
        default_language="english",
    ),
]

_READ_PREFS = {
    "primary": Primary,
    "primarypreferred": PrimaryPreferred,
    "secondary": Secondary,
    "secondarypreferred": SecondaryPreferred,
    "nearest": Nearest,
}

# Поля для списків / fallback-пошуку (без важкого transcript)
_LIST_PROJECTION = {
    "_id": 0,
    "episode_id": 1,
    "show_id": 1,
    "show_title": 1,
    "title": 1,
    "description": 1,
    "topics": 1,
    "guest_names": 1,
    "published": 1,
    "duration_sec": 1,
}

# Ліміти для fallback-пошуку (regex = повний скан колекції на кожній шарді)
# Деградований режим має бути ДЕШЕВИМ: коли ES лежить, увесь пошуковий трафік
# переходить на MongoDB, яка паралельно приймає запис. Тож: жорсткий ліміт часу,
# підрахунок лише до 1000 (UI покаже «1000+»), без сортування всіх збігів за textScore.
_FALLBACK_MAX_TIME_MS = 800
# Каталог рахує збіги лише до 1000 (50 сторінок по 20; UI покаже «1000+»):
# кожен порахований документ — випадкове читання з диска на шарді.
# Ліміт підрахунку каталогу з фільтрами. Колекція шардована за хешем show_id, тому count на кожній
# шарді проходить SHARDING_FILTER → FETCH: читає з диска цілий документ (~16 КБ з транскрипцією) на
# кожен збіг, і покрити це індексом не можна (хешований ключ). Ліміт 1000 = до 3000 документів на
# підрахунок (до 1 с під записом), 200 = до 600 (10 сторінок; UI показує «200+»).
_LIST_COUNT_CAP = 200
_LIST_COUNT_MAX_TIME_MS = 300
_COUNT_CACHE_TTL_SEC = 30.0
_INDEX_RETRY_SEC = 30.0


def read_preference(name: str):
    """Назва read preference ("secondaryPreferred") -> об'єкт pymongo."""
    cls = _READ_PREFS.get(name.replace("_", "").lower(), PrimaryPreferred)
    return cls()


def write_concern_w(value: str) -> int | str:
    """'majority' -> 'majority', '2' -> 2."""
    return int(value) if str(value).isdigit() else value


@contextmanager
def _timed(op: str):
    """DEBUG-лог тривалості операції: mongo.<op> 12.3ms."""
    t0 = time.perf_counter()
    try:
        yield
    finally:
        if log.isEnabledFor(logging.DEBUG):
            log.debug("mongo.%s %.1fms", op, (time.perf_counter() - t0) * 1000)


def _strip_id(doc: dict[str, Any]) -> dict[str, Any]:
    doc.pop("_id", None)
    return doc


class MongoService(MongoServiceBase):
    """Реалізація основного сховища документів (MongoDB) через motor."""

    def __init__(self, uri: str | None = None, db_name: str | None = None) -> None:
        self._uri = uri or settings.mongo_uri
        self._db_name = db_name or settings.mongo_db
        self._client: AsyncIOMotorClient | None = None
        self._db = None
        self._collection = None
        self._analytics = None  # колекція з read preference для аналітики
        self._schema_ready = False
        self._schema_attempt_ts = 0.0
        # filter → (monotonic ts, count): кеш підрахунків каталогу (див. list_episodes)
        self._count_cache: dict[str, tuple[float, int]] = {}
        # Клієнт запису з таймаутом операції (CSOT, timeoutMS): запис у недоступну шарду
        # обривається за mongo_shard_write_timeout_ms, а не висить хвилинами (див. loader/shard_writer.py)
        self._writer_client: AsyncIOMotorClient | None = None
        # Встановлює ShardedWriter: фільтр {"show_id": {"$in": [...]}} лише по живих шардах (або None)
        # і список недоступних шард — читання каталогу не чекають на "мертву" шарду
        self.read_guard: Any = None
        self.unavailable_shards: Any = None
        self.spill_active = False

    supports_routing = True

    # --- Lifecycle ---

    async def startup(self) -> None:
        self._client = AsyncIOMotorClient(
            self._uri,
            serverSelectionTimeoutMS=settings.mongo_server_selection_timeout_ms,
            retryWrites=True,
            retryReads=True,
            w=write_concern_w(settings.mongo_write_concern),
            journal=settings.mongo_journal,
            readPreference=read_preference(settings.mongo_read_preference).mongos_mode,
        )
        self._writer_client = AsyncIOMotorClient(
            self._uri,
            timeoutMS=settings.mongo_shard_write_timeout_ms,
            retryWrites=True,
            w=write_concern_w(settings.mongo_write_concern),
            journal=settings.mongo_journal,
        )
        self._db = self._client[self._db_name]
        self._collection = self._db[COLLECTION]
        self._analytics = self._collection.with_options(
            read_preference=read_preference(settings.mongo_analytics_read_preference)
        )
        # Кластер може ще не бути готовим — не падаємо, повторимо пізніше
        await self.ensure_schema(raise_errors=False)
        log.info(
            "MongoService started: %s db=%s w=%s j=%s read=%s",
            self._uri,
            self._db_name,
            settings.mongo_write_concern,
            settings.mongo_journal,
            settings.mongo_read_preference,
        )

    async def shutdown(self) -> None:
        if self._writer_client:
            self._writer_client.close()
        if self._client:
            self._client.close()
            log.info("MongoService shutdown")

    # --- Схема: шардування + індекси ---

    async def _is_mongos(self) -> bool:
        hello = await self._client.admin.command("hello")
        return hello.get("msg") == "isdbgrid"

    async def _is_sharded(self) -> bool:
        meta = await self._client.config.collections.find_one(
            {"_id": f"{self._db_name}.{COLLECTION}"}
        )
        return bool(meta) and not meta.get("dropped", False)

    async def ensure_schema(self, raise_errors: bool = True) -> bool:
        """Ідемпотентно: шардує колекцію (якщо підключені до mongos) і створює індекси.

        Повертає True, якщо все готово. При raise_errors=False помилки
        логуються як WARNING (кластер ще піднімається) і буде повторна спроба.
        """
        self._schema_attempt_ts = time.monotonic()
        try:
            with _timed("ensure_schema"):
                if await self._is_mongos() and not await self._is_sharded():
                    try:
                        await self._client.admin.command("enableSharding", self._db_name)
                    except OperationFailure as e:  # уже ввімкнено / не потрібно в 7.x
                        log.debug("enableSharding(%s): %s", self._db_name, e)
                    await self._client.admin.command(
                        "shardCollection",
                        f"{self._db_name}.{COLLECTION}",
                        key=SHARD_KEY,
                    )
                    log.info(
                        "MongoDB: %s.%s шардовано по %s", self._db_name, COLLECTION, SHARD_KEY
                    )
                await self._collection.create_indexes(INDEXES)
            self._schema_ready = True
            return True
        except Exception as e:
            self._schema_ready = False
            if raise_errors:
                raise
            log.warning("MongoDB: індекси/шардування поки не створені (%s) — повторю пізніше", e)
            return False

    async def _maybe_retry_schema(self) -> None:
        if not self._schema_ready and time.monotonic() - self._schema_attempt_ts > _INDEX_RETRY_SEC:
            await self.ensure_schema(raise_errors=False)

    # --- Читання при недоступній шарді ---

    def _guard(self) -> dict[str, Any] | None:
        """Фільтр по show_id живих шард (mongos шле запит лише на них) або None, якщо всі живі."""
        g = self.read_guard
        return g() if callable(g) else None

    def _down(self) -> list[str]:
        f = self.unavailable_shards
        return list(f()) if callable(f) else []

    def _agg_hint(self) -> dict[str, Any]:
        # $match по show_id $in (сотня значень) планувальник веде через hashed-індекс з випадковим
        # читанням документів: 70 с проти 5 с повного проходу — тому при фільтрі живих шард $natural
        return {"hint": {"$natural": 1}} if self._guard() else {}

    def _guarded(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        g = self._guard()
        return ([{"$match": g}] + pipeline) if g else pipeline

    async def _show_id_of(self, episode_id: str) -> str | None:
        """Знайти show_id епізоду — щоб наступна операція була targeted (одна шарда)."""
        doc = await self._collection.find_one({"episode_id": episode_id}, {"_id": 0, "show_id": 1})
        return doc.get("show_id") if doc else None

    # --- CRUD ---

    async def create_episode(self, episode: EpisodeCreate) -> Episode:
        self._count_cache.clear()
        data = episode.model_dump()
        with _timed("create_episode"):
            await self._collection.insert_one(dict(data))  # копія: insert додає _id
        return Episode(**data)

    async def get_episode(self, episode_id: str) -> EpisodeCard | None:
        guard = self._guard()
        with _timed("get_episode"):
            doc = await self._collection.find_one({"episode_id": episode_id, **(guard or {})}, {"_id": 0})
            if doc is None and (guard or self.spill_active):
                # документ міг бути тимчасово перерозподілений на живі шарди (spill)
                doc = await self.spill_get(episode_id)
        if doc is None:
            if guard:
                raise ComponentUnavailable(
                    "mongo", f"Епізод {episode_id}, ймовірно, на недоступній шарді ({', '.join(self._down())})")
            return None
        doc.pop("_target", None)
        return EpisodeCard(**doc)

    async def update_episode(
        self, episode_id: str, updates: dict[str, Any]
    ) -> Episode | None:
        self._count_cache.clear()
        updates = {k: v for k, v in updates.items() if k not in ("_id", "episode_id")}
        with _timed("update_episode"):
            show_id = await self._show_id_of(episode_id)
            if show_id is None:
                return None
            if not updates:
                doc = await self._collection.find_one(
                    {"show_id": show_id, "episode_id": episode_id}, {"_id": 0}
                )
            else:
                # Фільтр містить ключ шардування -> запит іде на ОДНУ шарду.
                # Зміна show_id (ключа шардування) теж дозволена: retryable write
                # + повний ключ шардування у фільтрі.
                doc = await self._collection.find_one_and_update(
                    {"show_id": show_id, "episode_id": episode_id},
                    {"$set": updates},
                    return_document=ReturnDocument.AFTER,
                    projection={"_id": 0},
                )
        if doc is None:
            return None
        return Episode(**doc)

    async def delete_episode(self, episode_id: str) -> bool:
        self._count_cache.clear()
        with _timed("delete_episode"):
            show_id = await self._show_id_of(episode_id)
            if show_id is None:
                return False
            result = await self._collection.delete_one(
                {"show_id": show_id, "episode_id": episode_id}
            )
        return result.deleted_count > 0

    # --- Фільтрація та пагінація ---

    @staticmethod
    def _filter(
        topic: str | None = None,
        year: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
    ) -> dict[str, Any]:
        q: dict[str, Any] = {}
        if topic:
            q["topics"] = topic
        if year:
            q["year"] = year
        if min_duration or max_duration:
            q["duration_sec"] = {}
            if min_duration:
                q["duration_sec"]["$gte"] = min_duration
            if max_duration:
                q["duration_sec"]["$lte"] = max_duration
        return q

    async def list_episodes(
        self,
        topic: str | None = None,
        year: int | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[EpisodeListItem]:
        q = self._filter(topic, year, min_duration, max_duration)
        guard = self._guard()
        if guard:
            q.update(guard)  # лише живі шарди: часткова, але миттєва відповідь
        page = max(1, page)
        page_size = max(1, page_size)
        skip = (page - 1) * page_size

        async def _count() -> int:
            if not q:
                # Без фільтрів — швидкий підрахунок з метаданих шард
                return await self._collection.estimated_document_count()
            # count з фільтром читає документи з диска (SHARDING_FILTER → FETCH, див.
            # _LIST_COUNT_CAP). Тому: ліміт («200+» в UI), таймаут 300 мс і кеш у пам'яті
            # на 30 с — для пагінації наближене total достатнє.
            ck = repr(sorted(q.items()))
            hit = self._count_cache.get(ck)
            now = time.monotonic()
            if hit is not None and now - hit[0] < _COUNT_CACHE_TTL_SEC:
                return hit[1]
            try:
                n = await self._collection.count_documents(q, limit=_LIST_COUNT_CAP, maxTimeMS=_LIST_COUNT_MAX_TIME_MS)
            except ExecutionTimeout:
                n = _LIST_COUNT_CAP
            if len(self._count_cache) > 1000:
                self._count_cache.clear()
            self._count_cache[ck] = (now, n)
            return n

        with _timed("list_episodes"):
            cursor = (
                self._collection.find(q, _LIST_PROJECTION)
                .sort("published", DESCENDING)
                .skip(skip)
                .limit(page_size)
            )
            # Підрахунок і сторінка — паралельно (різні запити до mongos)
            total, docs = await asyncio.gather(_count(), cursor.to_list(length=page_size))

        return PaginatedResponse(
            items=[EpisodeListItem(**doc) for doc in docs],
            total=total,
            page=page,
            page_size=page_size,
            pages=max(1, math.ceil(total / page_size)),
            total_capped=bool(q) and total >= _LIST_COUNT_CAP,
            partial=bool(guard),
            unavailable_shards=self._down() if guard else [],
        )

    # --- Show ---

    async def get_show(self, show_id: str) -> ShowDetail | None:
        guard = self._guard()
        if guard and show_id not in guard["show_id"]["$in"]:
            raise ComponentUnavailable("mongo", f"Подкаст {show_id} зберігається на недоступній шарді "
                                                f"({', '.join(self._down())})")
        # Усі запити з show_id -> targeted (одна шарда)
        with _timed("get_show"):
            cursor = (
                self._collection.find({"show_id": show_id}, _LIST_PROJECTION | {"host_ids": 1, "host_names": 1})
                .sort("published", DESCENDING)
                .limit(10)
            )
            episodes = await cursor.to_list(length=10)
            if not episodes:
                return None
            count = await self._collection.count_documents({"show_id": show_id})

        first = episodes[0]
        recent = [
            {
                "episode_id": e["episode_id"],
                "title": e["title"],
                "published": e["published"],
                "duration_sec": e["duration_sec"],
            }
            for e in episodes
        ]

        return ShowDetail(
            show_id=show_id,
            show_title=first.get("show_title", ""),
            topics=first.get("topics", []),
            host_ids=first.get("host_ids", []),
            host_names=first.get("host_names", []),
            episode_count=count,
            recent_episodes=recent,
        )

    # --- Bulk ---

    async def bulk_insert_episodes(self, episodes: list[dict[str, Any]]) -> int:
        """Ідемпотентна вставка батчу. Повертає кількість НОВИХ документів.

        Дублікати (11000) ігноруються; будь-яка інша помилка пробрасується,
        щоб завантажувач повторив батч (вставлені частково документи при
        повторі дадуть 11000 і будуть пропущені).
        """
        if not episodes:
            return 0
        await self._maybe_retry_schema()
        return await self._insert_idempotent(self._collection, episodes)

    async def insert_routed(self, episodes: list[dict[str, Any]]) -> int:
        """Те саме, що bulk_insert_episodes, але через клієнт з таймаутом операції (CSOT).

        Викликає ShardedWriter для документів ОДНІЄЇ шарди: якщо шарда не відповідає,
        виняток прилетить за mongo_shard_write_timeout_ms, і документи підуть у її чергу.
        """
        if not episodes:
            return 0
        coll = self._writer_client[self._db_name][COLLECTION]
        return await self._insert_idempotent(coll, episodes)

    async def _insert_idempotent(self, coll, episodes: list[dict[str, Any]]) -> int:
        # Копії без _id: insert_many мутує документи (додає ObjectId), а ті самі
        # dict-и паралельно йдуть в ES / Neo4j і можуть бути повторені.
        docs = [{k: v for k, v in ep.items() if k != "_id"} for ep in episodes]
        t0 = time.perf_counter()
        try:
            result = await coll.insert_many(docs, ordered=False)
            inserted = len(result.inserted_ids)
            dups = 0
        except BulkWriteError as e:
            details = e.details or {}
            write_errors = details.get("writeErrors", [])
            other = [w for w in write_errors if w.get("code") != DUPLICATE_KEY]
            if other or details.get("writeConcernErrors"):
                log.warning(
                    "mongo.bulk_insert: %d помилок (не дублікати), writeConcernErrors=%d — пробрасую",
                    len(other),
                    len(details.get("writeConcernErrors", [])),
                )
                raise
            inserted = details.get("nInserted", 0)
            dups = len(write_errors)
        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                "mongo.bulk_insert %.1fms n=%d inserted=%d dup=%d",
                (time.perf_counter() - t0) * 1000,
                len(docs),
                inserted,
                dups,
            )
        return inserted

    # --- Карта шардування та тимчасовий перерозподіл (spill) ---

    async def load_chunk_map(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Чанки колекції епізодів з config.chunks: [{"min": межа хешу, "shard": ...}], усі шарди."""
        cfg = self._client.config
        meta = await cfg.collections.find_one({"_id": f"{self._db_name}.{COLLECTION}"}, {"uuid": 1})
        if not meta:
            return [], []
        chunks = await cfg.chunks.find({"uuid": meta["uuid"]}, {"min": 1, "shard": 1, "_id": 0}).to_list(None)
        shards = [d["_id"] async for d in cfg.shards.find({}, {"_id": 1})]
        return [{"min": c["min"]["show_id"], "shard": c["shard"]} for c in chunks], shards

    async def distinct_shows(self) -> list[str]:
        return [str(s) for s in await self._collection.distinct("show_id", maxTimeMS=5000)]

    def _spill_coll(self, live_shard: str):
        return self._writer_client[f"{self._db_name}_spill_{live_shard}"][COLLECTION]

    async def ensure_spill_dbs(self, shards: list[str]) -> None:
        """Бази {db}_spill_{shard} з PRIMARY-шардою = shard (створюються заздалегідь, поки
        config-сервери доступні): незашардована колекція живе цілком на своїй шарді, тож
        "перерозподілити дані між іншими шардами" = писати в spill-бази живих шард."""
        for sh in shards:
            name = f"{self._db_name}_spill_{sh}"
            try:
                await self._client.admin.command({"enableSharding": name, "primaryShard": sh})
            except OperationFailure as e:
                log.debug("enableSharding(%s): %s", name, e)
            coll = self._client[name][COLLECTION]
            await coll.create_index([("episode_id", ASCENDING)], unique=True, name="episode_id_u")
            await coll.create_index([("_target", ASCENDING)], name="target_1")

    async def spill_insert(self, live_shard: str, docs: list[dict[str, Any]], target: str) -> int:
        marked = [{**d, "_target": target} for d in docs]
        return await self._insert_idempotent(self._spill_coll(live_shard), marked)

    async def spill_take(self, live_shard: str, target: str, n: int) -> list[dict[str, Any]]:
        docs = await self._spill_coll(live_shard).find({"_target": target}, {"_id": 0}).limit(n).to_list(n)
        for d in docs:
            d.pop("_target", None)
        return docs

    async def spill_delete(self, live_shard: str, episode_ids: list[str]) -> int:
        res = await self._spill_coll(live_shard).delete_many({"episode_id": {"$in": episode_ids}})
        return res.deleted_count

    async def spill_counts(self, live_shard: str) -> dict[str, int]:
        out: dict[str, int] = {}
        async for d in self._spill_coll(live_shard).aggregate([{"$group": {"_id": "$_target", "n": {"$sum": 1}}}]):
            out[str(d["_id"])] = int(d["n"])
        return out

    async def _spill_db_names(self) -> list[str]:
        # НЕ list_database_names: через mongos listDatabases опитує всі шарди і висить на мертвій;
        # config.databases читається лише з config-серверів
        cur = self._client.config.databases.find({"_id": {"$regex": f"^{re.escape(self._db_name)}_spill_"}}, {"_id": 1})
        return [d["_id"] async for d in cur]

    async def spill_get(self, episode_id: str) -> dict[str, Any] | None:
        dbs = await self._spill_db_names()
        down = set(self._down())
        for name in dbs:
            if name.rsplit("_spill_", 1)[-1] in down:
                continue
            doc = await self._client[name][COLLECTION].find_one({"episode_id": episode_id}, {"_id": 0})
            if doc:
                return doc
        return None

    async def drop_spill(self) -> None:
        for name in await self._spill_db_names():
            await self._client[name][COLLECTION].delete_many({})

    # --- Агрегації (read preference для аналітики -> розвантаження PRIMARY) ---

    async def count_by_topic(self) -> dict[str, int]:
        pipeline = self._guarded([
            {"$unwind": "$topics"},
            {"$group": {"_id": "$topics", "count": {"$sum": 1}}},
        ])
        result: dict[str, int] = {}
        with _timed("count_by_topic"):
            async for doc in self._analytics.aggregate(pipeline, **self._agg_hint()):
                result[doc["_id"]] = doc["count"]
        return result

    async def avg_duration_by_topic(self) -> dict[str, float]:
        pipeline = self._guarded([
            {"$unwind": "$topics"},
            {"$group": {"_id": "$topics", "avg": {"$avg": "$duration_sec"}}},
        ])
        result: dict[str, float] = {}
        with _timed("avg_duration_by_topic"):
            async for doc in self._analytics.aggregate(pipeline, **self._agg_hint()):
                result[doc["_id"]] = doc["avg"]
        return result

    async def total_count(self) -> int:
        """Швидкий підрахунок (метадані шард, O(1)) — для статистики під навантаженням.

        count_documents({}) на великій шардованій колекції сканує індекс на всіх
        шардах; estimated_document_count через mongos сумує лічильники шард.
        Після чистих записів значення точне; для перевірки "нічого не втрачено"
        використовуйте count_exact().
        """
        with _timed("total_count"):
            try:
                return await self._collection.estimated_document_count()
            except OperationFailure:
                return await self._collection.count_documents({})

    async def count_exact(self) -> int:
        """Точний підрахунок (фільтрує orphan-документи під час міграцій чанків)."""
        with _timed("count_exact"):
            return await self._collection.count_documents({})

    async def drop_all(self) -> None:
        """Видалити всі епізоди, ЗАЛИШИВШИ колекцію шардованою.

        drop + shardCollection + createIndexes: миттєво для будь-якого обсягу
        (delete_many по сотнях тисяч документів з w=majority — десятки секунд).
        Якщо пере-шардування не вдалося (напр. не mongos) — fallback delete_many.
        """
        self._count_cache.clear()
        with _timed("drop_all"):
            await self._collection.drop()
            try:
                await self.ensure_schema(raise_errors=True)
            except Exception as e:
                log.warning("MongoDB: не вдалося пере-шардувати після drop (%s) — delete_many", e)
                await self._collection.delete_many({})
        log.info("MongoDB: усі епізоди видалено (колекція шардована заново)")

    # --- Розширення: CQRS, відмовостійкість, resync ---

    async def get_many(self, episode_ids: list[str]) -> list[dict[str, Any]]:
        """Повні документи за списком episode_id; порядок як у вхідному списку."""
        if not episode_ids:
            return []
        found: dict[str, dict[str, Any]] = {}
        with _timed("get_many"):
            for i in range(0, len(episode_ids), 1000):
                chunk = episode_ids[i : i + 1000]
                async for doc in self._collection.find({"episode_id": {"$in": chunk}}, {"_id": 0}):
                    found[doc["episode_id"]] = doc
        return [found[i] for i in episode_ids if i in found]

    async def iter_all(self, batch_size: int = 500) -> AsyncIterator[list[dict[str, Any]]]:
        """Батчі всіх документів (без _id), keyset-пагінація по _id.

        Кожен батч — окремий запит {_id > last}, тож ітерація не ламається через
        таймаут курсора чи перевибори PRIMARY посеред resync.
        """
        batch_size = max(1, batch_size)
        last_id = None
        while True:
            q = {"_id": {"$gt": last_id}} if last_id is not None else {}
            with _timed("iter_all.batch"):
                docs = await (
                    self._collection.find(q).sort("_id", ASCENDING).limit(batch_size).to_list(batch_size)
                )
            if not docs:
                return
            last_id = docs[-1]["_id"]
            yield [_strip_id(d) for d in docs]
            if len(docs) < batch_size:
                return

    async def fallback_search(self, request: SearchRequest) -> SearchResponse:
        """Деградований пошук без Elasticsearch: $text по текстовому індексу MongoDB
        (title^3, show_title^1, стемінг english).

        Гірше за ES (немає fuzziness, фасетів, підсвічування транскриптів), але
        працює за мілісекунди завдяки інвертованому індексу всередині MongoDB.
        """
        t0 = time.perf_counter()
        term = request.query.strip()
        page = max(1, request.page)
        page_size = max(1, request.page_size)
        q = self._filter(request.topic, request.year, request.min_duration, request.max_duration)
        q.update(self._guard() or {})
        projection = dict(_LIST_PROJECTION)
        if term:
            q["$text"] = {"$search": term}

        with _timed("fallback_search"):
            cursor = self._collection.find(q, projection)
            sort = {"newest": ("published", DESCENDING), "oldest": ("published", ASCENDING),
                    "longest": ("duration_sec", DESCENDING), "shortest": ("duration_sec", ASCENDING)}.get(
                getattr(request, "sort", "relevance"))
            if sort:
                cursor = cursor.sort(*sort)
            elif not term:
                cursor = cursor.sort("published", DESCENDING)
            # Без textScore і без count. Проєкція {$meta: "textScore"} змушує MongoDB зібрати й оцінити
            # УСІ збіги (етап TEXT_OR) до limit, а count по $text так само проходить усі збіги: на 2 млн
            # документів це 0,8–4,6 с і тайм-аут (503 замість деградованої відповіді). Без них $text —
            # потоковий OR по інвертованому індексу: 4–6 мс. Беремо page_size + 1, щоб знати, чи є ще;
            # total — нижня межа («N+» в UI), як і в каталозі.
            skip = (page - 1) * page_size
            cursor = cursor.skip(skip).limit(page_size + 1).max_time_ms(_FALLBACK_MAX_TIME_MS)
            docs = await cursor.to_list(length=page_size + 1)
            more = len(docs) > page_size
            docs = docs[:page_size]
            total = skip + len(docs) + (1 if more else 0)

        # Підсвічування — по кожному слову запиту (як приблизний аналог ES highlight)
        words = [re.escape(w) for w in re.findall(r"\w+", term) if len(w) > 2]
        hl = re.compile("|".join(words), re.IGNORECASE) if words else None
        hits = []
        for d in docs:
            highlights: dict[str, list[str]] = {}
            if hl is not None:
                title = d.get("title", "")
                if hl.search(title):
                    highlights["title"] = [hl.sub(lambda m: f"<em>{m.group(0)}</em>", title)]
                desc = d.get("description", "")
                m = hl.search(desc)
                if m:
                    start = max(0, m.start() - 60)
                    frag = desc[start : m.end() + 90]
                    highlights["description"] = [hl.sub(lambda x: f"<em>{x.group(0)}</em>", frag)]
            hits.append(
                SearchHit(
                    episode_id=d["episode_id"],
                    show_title=d.get("show_title", ""),
                    title=d.get("title", ""),
                    topics=d.get("topics", []),
                    published=d.get("published", ""),
                    duration_sec=d.get("duration_sec", 0),
                    # Наближена релевантність (як ваги індексу: title×3, show_title×1) — без textScore
                    score=float(1 + (3 * len(hl.findall(d.get("title", ""))) + len(hl.findall(d.get("show_title", ""))))
                                if hl is not None else 1.0),
                    highlights=highlights,
                )
            )

        return SearchResponse(
            hits=hits,
            total=total,
            page=page,
            page_size=page_size,
            source="mongo-fallback",
            took_ms=round((time.perf_counter() - t0) * 1000, 2),
            degraded=True,
            total_capped=more,
        )

    async def ping(self) -> float:
        """Пінг mongos (admin ping). Затримка в мс; виняток якщо недоступно."""
        t0 = time.perf_counter()
        await self._client.admin.command("ping")
        ms = (time.perf_counter() - t0) * 1000
        log.debug("mongo.ping %.1fms", ms)
        return ms
