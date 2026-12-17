"""Базові індекси episodes: ключ шардування, унікальний натуральний ключ, фільтри."""

from __future__ import annotations

from pymongo import ASCENDING, IndexModel

from app.migrations.runner import EPISODES, drop_index_if_exists, ensure_index

# Ключ шардування першим: shardCollection на непорожній колекції потребує його
INDEXES = [
    IndexModel([("show_id", "hashed")], name="show_id_hashed"),
    IndexModel([("show_id", ASCENDING), ("episode_id", ASCENDING)], name="show_id_1_episode_id_1", unique=True),
    IndexModel([("episode_id", ASCENDING)], name="episode_id_1"),
    IndexModel([("show_id", ASCENDING)], name="show_id_1"),
    IndexModel([("topics", ASCENDING)], name="topics_1"),
    IndexModel([("year", ASCENDING)], name="year_1"),
    IndexModel([("duration_sec", ASCENDING)], name="duration_sec_1"),
    IndexModel([("published", ASCENDING)], name="published_1"),
]

SHARD_KEY_INDEX = "show_id_hashed"


async def up(db) -> None:
    coll = db[EPISODES]
    for idx in INDEXES:
        await ensure_index(coll, idx)


async def down(db) -> None:
    coll = db[EPISODES]
    for idx in reversed(INDEXES):
        name = idx.document["name"]
        # Індекс ключа шардування сервер не дає видалити, поки колекція шардована
        await drop_index_if_exists(coll, name, tolerate_errors=name == SHARD_KEY_INDEX)
