"""Карта шардування MongoDB на боці застосунку: show_id → шарда.

Навіщо: щоб при недоступності ОДНІЄЇ шарди генератор писав документи двох
інших шард напряму (з тією ж швидкістю), а документи недоступної шарди —
у її чергу, не чекаючи таймаутів mongos. Для цього бекенду треба знати, на
яку шарду потрапить кожен документ, ще ДО запису.

Ключ шардування — {show_id: "hashed"}. MongoDB рахує хеш так
(src/mongo/db/hasher.cpp, BSONElementHasher::hash64, seed = 0):
    md5( int32 seed | int32 canonicalType | int32 len(str)+1 | str | 0x00 )
і бере перші 8 байт дайджесту як little-endian int64. Для рядка
canonicalType = 15. Значення звірені з $toHashedIndexKey на живому кластері
(тест tests/test_shard_writer.py містить еталонні пари).

Діапазони хешів (чанки) і шарди, яким вони належать, читаються з
config.chunks і періодично оновлюються (балансувальник може переносити чанки).
"""

from __future__ import annotations

import bisect
import hashlib
import struct
from typing import Any, Iterable

_SEED = 0
_STRING_CANONICAL_TYPE = 15
MIN_HASH = -(2**63)


def hashed_key(value: str) -> int:
    """Значення hashed-індексу MongoDB для рядкового ключа (як $toHashedIndexKey)."""
    b = value.encode("utf-8")
    digest = hashlib.md5(
        struct.pack("<iii", _SEED, _STRING_CANONICAL_TYPE, len(b) + 1) + b + b"\x00"
    ).digest()
    return struct.unpack("<q", digest[:8])[0]


def _bound(v: Any) -> int:
    """Межа чанка з config.chunks → int (MinKey → мінімум int64)."""
    if isinstance(v, int):
        return v
    # bson.MinKey / MaxKey та Int64 без імпорту bson у цьому модулі
    name = v.__class__.__name__
    if name == "MinKey":
        return MIN_HASH
    if name == "MaxKey":
        return 2**63
    return int(v)


class ShardMap:
    """Відсортовані діапазони чанків → шарда, плюс відомі show_id по шардах."""

    def __init__(self) -> None:
        self._mins: list[int] = []
        self._shards: list[str] = []
        self.shards: list[str] = []
        self.shows: dict[str, str] = {}  # show_id → шарда (кеш, щоб не хешувати повторно)
        self.version = 0
        self.loaded_at = 0.0

    @property
    def loaded(self) -> bool:
        return bool(self._mins)

    def load(self, chunks: Iterable[dict[str, Any]], all_shards: Iterable[str] | None = None,
             now: float = 0.0) -> None:
        """chunks: [{"min": <межа>, "shard": "shard1RS"}, ...] у будь-якому порядку."""
        pairs = sorted((_bound(c["min"]), str(c["shard"])) for c in chunks)
        if not pairs:
            return
        self._mins = [p[0] for p in pairs]
        self._shards = [p[1] for p in pairs]
        self.shards = sorted(set(self._shards) | set(all_shards or ()))
        self.version += 1
        self.loaded_at = now
        # перерахувати кеш show_id під нові межі (чанки могли переїхати)
        for s in list(self.shows):
            self.shows[s] = self._lookup(hashed_key(s))

    def to_json(self) -> dict[str, Any]:
        return {"mins": self._mins, "shards": self._shards, "all": self.shards}

    def load_json(self, data: dict[str, Any], now: float = 0.0) -> None:
        self.load(({"min": m, "shard": s} for m, s in zip(data["mins"], data["shards"])),
                  data.get("all"), now)

    def _lookup(self, h: int) -> str:
        i = bisect.bisect_right(self._mins, h) - 1
        return self._shards[max(0, i)]

    def shard_for(self, show_id: str) -> str:
        sh = self.shows.get(show_id)
        if sh is None:
            sh = self._lookup(hashed_key(show_id))
            self.shows[show_id] = sh
        return sh

    def remember_shows(self, show_ids: Iterable[str]) -> None:
        for s in show_ids:
            if s not in self.shows:
                self.shows[s] = self._lookup(hashed_key(s))

    def shows_on(self, shards: set[str]) -> list[str]:
        return sorted(s for s, sh in self.shows.items() if sh in shards)

    def group(self, docs: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for d in docs:
            out.setdefault(self.shard_for(str(d["show_id"])), []).append(d)
        return out
