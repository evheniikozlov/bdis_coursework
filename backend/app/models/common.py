from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int
    # total — нижня межа (підрахунок обірвано на ліміті): UI показує «200+»
    total_capped: bool = False
    # частина шард MongoDB недоступна: показано дані лише з живих (каталог не чекає на "мертву" шарду)
    partial: bool = False
    unavailable_shards: list[str] = []
