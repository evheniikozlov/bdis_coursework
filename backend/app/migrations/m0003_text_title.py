"""Текстовий індекс text_title (title×3 + show_title) замість важкого text_title_description."""

from __future__ import annotations

from pymongo import TEXT, IndexModel

from app.migrations.runner import EPISODES, drop_index_if_exists, ensure_index

# Legacy-варіант з description важив ~180 МБ і різав запис з 475 до 390 док/с;
# title+show_title — ~9 МБ. У колекції може бути лише ОДИН текстовий індекс,
# тому legacy треба видалити ДО створення нового (інакше IndexOptionsConflict).
LEGACY = "text_title_description"

INDEX = IndexModel(
    [("title", TEXT), ("show_title", TEXT)],
    name="text_title",
    weights={"title": 3, "show_title": 1},
    default_language="english",
)


async def up(db) -> None:
    await drop_index_if_exists(db[EPISODES], LEGACY)
    await ensure_index(db[EPISODES], INDEX)


async def down(db) -> None:
    # Legacy-індекс свідомо НЕ відновлюємо: до 0003 його могло й не бути,
    # а відкат не повинен повертати відомо шкідливий для запису індекс.
    # Без текстового індексу $text-fallback пошуку в MongoService вимкнеться.
    await drop_index_if_exists(db[EPISODES], INDEX.document["name"])
