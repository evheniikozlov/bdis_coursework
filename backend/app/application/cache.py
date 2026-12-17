"""Ключ кешу пошуку та політика інвалідації (епохи).

Ключ:  search:v{epoch}:{normalized}|{topic}|{year}|{min}|{max}|{page}|{page_size}
       напр. "search:v12:машин навчан|ml||||1|20"

Інвалідація епохою: замість SCAN+DEL усіх ключів при кожному записі
просто INCR cache:epoch — нові запити будують ключі з новою епохою (MISS →
свіжі дані з ES), а старі ключі ніхто більше не читає і вони зникають по TTL.
Це O(1) незалежно від кількості ключів. Під час генерації епоха
інкрементується не частіше ніж раз на settings.cache_epoch_interval_sec,
тож кеш працює (hit rate > 0), а дані застарівають не більше ніж на цей інтервал.
"""

from __future__ import annotations

from app.core.text import normalize_query
from app.models.search import SearchRequest


def _s(v: object) -> str:
    return "" if v is None else str(v)


def search_cache_key(epoch: int, request: SearchRequest, normalized: str | None = None) -> str:
    norm = normalize_query(request.query) if normalized is None else normalized
    parts = (
        norm,
        _s(request.topic),
        _s(request.year),
        _s(request.min_duration),
        _s(request.max_duration),
        str(request.page),
        str(request.page_size),
    ) + ((request.sort,) if request.sort != "relevance" else ())
    return f"search:v{epoch}:" + "|".join(parts)


def request_filters(request: SearchRequest) -> dict[str, object]:
    return {
        k: v
        for k, v in (
            ("topic", request.topic),
            ("year", request.year),
            ("min_duration", request.min_duration),
            ("max_duration", request.max_duration),
        )
        if v not in (None, "")
    }
