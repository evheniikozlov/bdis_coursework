"""Мінімальний ODM (Object-Document Mapper) поверх Pydantic v2 + motor.

Патерн — Data Mapper (а не Active Record): модель (`Document`) нічого не знає
про підключення до БД, лише описує *мапінг* (колекція, натуральний ключ, ключ
шардування, версія схеми). Усі операції з БД виконує `Repository[T]`, який
отримує motor-колекцію ззовні. Так модель лишається чистою (її можна
серіалізувати, тестувати без БД), а репозиторій легко підмінити фейком.

Що дає цей шар понад «голий» motor:

* `key_filter()` — фільтр за натуральним ключем, який ЗАВЖДИ містить ключ
  шардування (`show_id`) → mongos маршрутизує запит на одну шарду
  (targeted operation), а не розсилає на всі (scatter-gather);
* `projection(Model)` — Mongo-проєкція з полів pydantic-моделі списку
  (наприклад, `EpisodeListItem`) → списки не тягнуть важкий `transcript`;
* лінива міграція схеми під час читання (upcasting): кожен документ зберігає
  `_schema_v`; якщо прочитаний документ старіший за `__schema_version__`,
  до нього по черзі застосовуються зареєстровані upcaster-и (v1→v2→…), тож
  стара схема не вимагає «стоп-світ» перезапису всієї колекції;
* ідемпотентний `insert_many(ordered=False)` — дублікати (E11000) тихо
  пропускаються, повертається кількість реально вставлених документів.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from typing import Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel
from pymongo.errors import BulkWriteError

from app.models.episode import Episode

log = logging.getLogger("app.core.odm")

SCHEMA_FIELD = "_schema_v"
DUPLICATE_KEY = 11000

Upcaster = Callable[[dict[str, Any]], dict[str, Any]]
T = TypeVar("T", bound="Document")


class Document(BaseModel):
    """Базовий клас документа. Метадані мапінгу — на рівні класу (ClassVar)."""

    __collection__: ClassVar[str] = ""
    __id_fields__: ClassVar[tuple[str, ...]] = ()
    __shard_key__: ClassVar[str | None] = None
    __schema_version__: ClassVar[int] = 1
    # {from_version: fn(doc) -> doc} — свій словник у кожного підкласу
    __upcasters__: ClassVar[dict[int, Upcaster]] = {}

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        # Окремий реєстр для кожного підкласу (не ділимо словник з батьком)
        if "__upcasters__" not in cls.__dict__:
            cls.__upcasters__ = dict(cls.__upcasters__)
        if cls.__shard_key__ and cls.__id_fields__ and cls.__shard_key__ not in cls.__id_fields__:
            raise TypeError(
                f"{cls.__name__}: ключ шардування {cls.__shard_key__!r} має входити в "
                f"__id_fields__ {cls.__id_fields__}, інакше key_filter() не буде targeted"
            )

    # ------------------------------------------------------------ upcasting

    @classmethod
    def upcaster(cls, from_version: int) -> Callable[[Upcaster], Upcaster]:
        """Декоратор: зареєструвати перетворення документа `from_version` → `from_version+1`.

        Приклад::

            @EpisodeDocument.upcaster(from_version=1)
            def _v1_to_v2(doc): ...
        """
        if from_version < 1 or from_version >= cls.__schema_version__:
            raise ValueError(
                f"{cls.__name__}: upcaster з v{from_version} не має сенсу "
                f"(поточна версія схеми v{cls.__schema_version__})"
            )

        def register(fn: Upcaster) -> Upcaster:
            cls.__upcasters__[from_version] = fn
            return fn

        return register

    @classmethod
    def upcast(cls, doc: dict[str, Any]) -> dict[str, Any]:
        """Довести сирий документ до поточної версії схеми (без валідації).

        Документ без `_schema_v` вважається v1 (записаний до появи версіонування).
        """
        version = int(doc.get(SCHEMA_FIELD) or 1)
        if version > cls.__schema_version__:
            raise ValueError(
                f"{cls.__name__}: документ має схему v{version}, код знає лише "
                f"до v{cls.__schema_version__} — оновіть застосунок"
            )
        while version < cls.__schema_version__:
            fn = cls.__upcasters__.get(version)
            if fn is None:
                raise LookupError(f"{cls.__name__}: немає upcaster-а v{version}→v{version + 1}")
            doc = fn(doc)
            version += 1
        doc[SCHEMA_FIELD] = version
        return doc

    # ------------------------------------------------------------ мапінг

    def to_mongo(self, exclude_none: bool = True) -> dict[str, Any]:
        """Модель → документ MongoDB (з міткою версії схеми `_schema_v`)."""
        data = self.model_dump(exclude_none=exclude_none)
        data[SCHEMA_FIELD] = self.__schema_version__
        return data

    @classmethod
    def from_mongo(cls: type[T], doc: Mapping[str, Any]) -> T:
        """Документ MongoDB → модель: прибрати `_id`, застосувати upcaster-и, валідувати."""
        raw = dict(doc)
        raw.pop("_id", None)
        raw = cls.upcast(raw)
        raw.pop(SCHEMA_FIELD, None)
        return cls.model_validate(raw)

    @classmethod
    def projection(cls, model: type[BaseModel] | Iterable[str] | None = None) -> dict[str, int]:
        """Mongo-проєкція з полів pydantic-моделі (або списку полів).

        `_schema_v` включається завжди, щоб upcaster-и знали версію документа.
        """
        if model is None:
            model = cls
        fields = list(model.model_fields) if isinstance(model, type) else list(model)
        proj = {"_id": 0, **{f: 1 for f in fields}}
        proj[SCHEMA_FIELD] = 1
        return proj

    @classmethod
    def make_key_filter(cls, **key: Any) -> dict[str, Any]:
        """Фільтр за (частиною) натурального ключа; попереджає про scatter-gather."""
        unknown = set(key) - set(cls.__id_fields__)
        if unknown:
            raise ValueError(f"{cls.__name__}: поля {sorted(unknown)} не входять у ключ {cls.__id_fields__}")
        if cls.__shard_key__ and cls.__shard_key__ not in key:
            log.debug("%s: запит без ключа шардування %r → broadcast на всі шарди", cls.__name__, cls.__shard_key__)
        # Ключ шардування першим — так його легше помітити в логах/explain
        ordered = sorted(key, key=lambda f: f != cls.__shard_key__)
        return {f: key[f] for f in ordered}

    def key_filter(self) -> dict[str, Any]:
        """Фільтр за натуральним ключем цього документа (включає ключ шардування)."""
        if not self.__id_fields__:
            raise TypeError(f"{type(self).__name__}: не задано __id_fields__")
        return self.make_key_filter(**{f: getattr(self, f) for f in self.__id_fields__})


# ---------------------------------------------------------------- репозиторій


class Repository(Generic[T]):
    """Data Mapper: CRUD для `Document`-моделі над motor-колекцією."""

    def __init__(self, model: type[T], collection: Any) -> None:
        self.model = model
        self.collection = collection

    async def get(self, **key: Any) -> T | None:
        """Один документ за натуральним ключем (targeted, якщо є ключ шардування)."""
        doc = await self.collection.find_one(self.model.make_key_filter(**key), {"_id": 0})
        return self.model.from_mongo(doc) if doc is not None else None

    async def find(
        self,
        filter: Mapping[str, Any] | None = None,
        *,
        projection_model: type[BaseModel] | None = None,
        sort: list[tuple[str, int]] | None = None,
        skip: int = 0,
        limit: int = 20,
    ) -> list[Any]:
        """Список документів. З `projection_model` — повертає екземпляри цієї
        (компактної) моделі й читає з БД лише її поля."""
        proj = self.model.projection(projection_model) if projection_model else {"_id": 0}
        cursor = self.collection.find(dict(filter or {}), proj)
        if sort:
            cursor = cursor.sort(sort)
        if skip:
            cursor = cursor.skip(skip)
        if limit:
            cursor = cursor.limit(limit)
        docs = await cursor.to_list(length=limit or None)
        if projection_model is None:
            return [self.model.from_mongo(d) for d in docs]
        out = []
        for d in docs:
            d = self.model.upcast(dict(d))  # upcaster-и мають бути толерантні до проєкції
            d.pop(SCHEMA_FIELD, None)
            out.append(projection_model.model_validate(d))
        return out

    async def insert_many(self, items: Iterable[T], ordered: bool = False) -> int:
        """Ідемпотентна пакетна вставка: дублікати ключа (E11000) пропускаються.

        Повертає кількість реально вставлених документів. Будь-яка інша
        помилка запису пробрасується далі.
        """
        docs = [i.to_mongo() for i in items]
        if not docs:
            return 0
        try:
            res = await self.collection.insert_many(docs, ordered=ordered)
            return len(res.inserted_ids)
        except BulkWriteError as e:
            details = e.details or {}
            errors = details.get("writeErrors", [])
            other = [er for er in errors if er.get("code") != DUPLICATE_KEY]
            if other or details.get("writeConcernErrors"):
                raise
            log.debug("insert_many: пропущено %d дублікатів", len(errors))
            return int(details.get("nInserted", 0))

    async def upsert(self, item: T) -> bool:
        """replace_one за натуральним ключем з upsert=True. True — якщо документ створено."""
        res = await self.collection.replace_one(item.key_filter(), item.to_mongo(), upsert=True)
        return res.upserted_id is not None

    async def delete(self, **key: Any) -> int:
        res = await self.collection.delete_one(self.model.make_key_filter(**key))
        return res.deleted_count

    async def count(self, filter: Mapping[str, Any] | None = None, limit: int | None = None) -> int:
        kwargs = {"limit": limit} if limit else {}
        return await self.collection.count_documents(dict(filter or {}), **kwargs)


# ---------------------------------------------------------------- мапінги колекцій


class EpisodeDocument(Episode, Document):
    """Мапінг колекції `episodes` (шардована за {show_id: "hashed"}).

    Поля успадковано з `app.models.episode.Episode`; натуральний ключ —
    (show_id, episode_id), він же унікальний індекс `show_id_1_episode_id_1`.

    Історія схеми:
      v1 — без поля `year` (рік виводився з `published` на льоту);
      v2 — `year: int` зберігається явно (індекси `year_1`, `year_1_published_-1`).
    """

    __collection__: ClassVar[str] = "episodes"
    __id_fields__: ClassVar[tuple[str, ...]] = ("show_id", "episode_id")
    __shard_key__: ClassVar[str | None] = "show_id"
    __schema_version__: ClassVar[int] = 2


@EpisodeDocument.upcaster(from_version=1)
def _episode_v1_to_v2(doc: dict[str, Any]) -> dict[str, Any]:
    """v1 → v2: вивести `year` з ISO-дати `published` (YYYY-MM-DD)."""
    if doc.get("year") is None:
        published = str(doc.get("published") or "")
        if published[:4].isdigit():
            doc["year"] = int(published[:4])
    return doc
