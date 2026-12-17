"""Складені індекси «фільтр + сортування за датою» для каталогу (тема/рік)."""

from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, IndexModel

from app.migrations.runner import EPISODES, drop_index_if_exists, ensure_index

# Без них кожна шарда сортувала б десятки тисяч документів у пам'яті (SORT stage);
# з ними — IXSCAN у потрібному порядку + limit.
INDEXES = [
    IndexModel([("topics", ASCENDING), ("published", DESCENDING)], name="topics_1_published_-1"),
    IndexModel([("year", ASCENDING), ("published", DESCENDING)], name="year_1_published_-1"),
]


async def up(db) -> None:
    for idx in INDEXES:
        await ensure_index(db[EPISODES], idx)


async def down(db) -> None:
    for idx in reversed(INDEXES):
        await drop_index_if_exists(db[EPISODES], idx.document["name"])
