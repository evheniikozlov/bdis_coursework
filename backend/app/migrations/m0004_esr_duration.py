"""ESR-індекси каталогу: duration_sec у кінці складених індексів (Equality → Sort → Range)."""

from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, IndexModel

from app.migrations.runner import EPISODES, drop_index_if_exists, ensure_index

# Каталог фільтрує за темою/роком (рівність), сортує за датою і фільтрує діапазон тривалості.
# Без duration_sec в індексі діапазон перевірявся вже ПІСЛЯ читання документа з диска
# (~16 КБ з транскрипцією): на 1,5 млн документів «тема + тривалість + рік» — до 3,9 с.
# З duration_sec наприкінці індексу невідповідні ключі відкидаються ще в IXSCAN.
# Нові індекси замінюють (мають їх як префікс) три старі — кількість індексів, а отже
# і вартість запису, не змінюється.
INDEXES = [
    IndexModel([("topics", ASCENDING), ("published", DESCENDING), ("duration_sec", ASCENDING)],
               name="topics_1_published_-1_duration_sec_1"),
    IndexModel([("year", ASCENDING), ("published", DESCENDING), ("duration_sec", ASCENDING)],
               name="year_1_published_-1_duration_sec_1"),
    IndexModel([("published", DESCENDING), ("duration_sec", ASCENDING)], name="published_-1_duration_sec_1"),
]
SUPERSEDED = [
    IndexModel([("topics", ASCENDING), ("published", DESCENDING)], name="topics_1_published_-1"),
    IndexModel([("year", ASCENDING), ("published", DESCENDING)], name="year_1_published_-1"),
    IndexModel([("published", ASCENDING)], name="published_1"),
]


async def up(db) -> None:
    # Спершу нові (каталог не лишається без індексу ні на мить), потім видалення старих
    for idx in INDEXES:
        await ensure_index(db[EPISODES], idx)
    for idx in SUPERSEDED:
        await drop_index_if_exists(db[EPISODES], idx.document["name"])


async def down(db) -> None:
    for idx in SUPERSEDED:
        await ensure_index(db[EPISODES], idx)
    for idx in reversed(INDEXES):
        await drop_index_if_exists(db[EPISODES], idx.document["name"])
