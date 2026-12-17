"""In-process збирач метрик: 1-секундні кошики у вікні 120 с.

Що збирається:
  * api        — латентність HTTP-запитів /api/* (ASGI middleware у main.py)
  * read_op    — латентність операцій читання шару застосунку (пошук, картка,
                 граф...) — і від користувача, і від тіньового читача
  * source     — латентність окремих викликів БД при читанні (redis/elastic/mongo/neo4j)
  * write      — кількість записаних документів, час батчу та помилки по БД (завантажувач)
  * cache      — hit/miss
  * errors     — помилки читання / API 5xx

Перцентилі в summary рахуються за останні ~10 с; series — по одній точці на секунду.
Усе в пам'яті одного процесу (uvicorn з одним воркером), без блокувань —
викликається тільки з event loop.
"""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

WINDOW_SEC = 120
SUMMARY_SEC = 10
RATE_SEC = 5  # rps рахуємо за останні повні 5 с
MAX_SAMPLES = 5000  # на кошик на серію (захист пам'яті)

READ_SOURCES = ("redis", "elastic", "mongo", "neo4j")
WRITE_DBS = ("mongo", "elastic", "neo4j")


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 2)


class _Bucket:
    __slots__ = (
        "ts", "api", "api_errors", "read", "read_errors", "source",
        "write_n", "write_ms", "write_err", "cache_hit", "cache_miss",
    )

    def __init__(self, ts: int) -> None:
        self.ts = ts
        self.api: list[float] = []
        self.api_errors = 0
        self.read: list[float] = []
        self.read_errors = 0
        self.source: dict[str, list[float]] = defaultdict(list)
        self.write_n: dict[str, int] = defaultdict(int)
        self.write_ms: dict[str, list[float]] = defaultdict(list)
        self.write_err: dict[str, int] = defaultdict(int)
        self.cache_hit = 0
        self.cache_miss = 0


def _push(lst: list[float], v: float) -> None:
    if len(lst) < MAX_SAMPLES:
        lst.append(v)


class MetricsCollector:
    def __init__(self, window: int = WINDOW_SEC) -> None:
        self.window = window
        self._buckets: dict[int, _Bucket] = {}
        self.started_at = time.time()
        # Накопичувальні лічильники (з моменту старту процесу)
        self.total_api = 0
        self.total_reads = 0
        self.total_written: dict[str, int] = defaultdict(int)

    # --- запис ---

    def _bucket(self, now: float | None = None) -> _Bucket:
        sec = int(now if now is not None else time.time())
        b = self._buckets.get(sec)
        if b is None:
            b = _Bucket(sec)
            self._buckets[sec] = b
            if len(self._buckets) > self.window + 5:
                cutoff = sec - self.window - 2
                for k in [k for k in self._buckets if k < cutoff]:
                    del self._buckets[k]
        return b

    def record_api(self, ms: float, status: int = 200) -> None:
        b = self._bucket()
        _push(b.api, ms)
        self.total_api += 1
        if status >= 500:
            b.api_errors += 1

    def record_read(self, ms: float, ok: bool = True) -> None:
        """Одна операція читання шару застосунку (повний час)."""
        b = self._bucket()
        _push(b.read, ms)
        self.total_reads += 1
        if not ok:
            b.read_errors += 1

    def record_source(self, source: str, ms: float) -> None:
        """Один виклик конкретної БД під час читання."""
        _push(self._bucket().source[source], ms)

    def record_write(self, db: str, n: int, ms: float) -> None:
        b = self._bucket()
        b.write_n[db] += n
        _push(b.write_ms[db], ms)
        self.total_written[db] += n

    def record_write_error(self, db: str, n: int = 1) -> None:
        self._bucket().write_err[db] += n

    def record_cache(self, hit: bool) -> None:
        b = self._bucket()
        if hit:
            b.cache_hit += 1
        else:
            b.cache_miss += 1

    def reset(self) -> None:
        self._buckets.clear()
        self.total_written.clear()

    # --- читання ---

    def _range(self, seconds: int, include_current: bool = True) -> list[_Bucket]:
        now = int(time.time())
        start = now - seconds + (1 if include_current else 0)
        end = now if include_current else now - 1
        return [self._buckets[s] for s in range(start, end + 1) if s in self._buckets]

    def write_rps(self, db: str, seconds: int = RATE_SEC) -> float:
        bs = self._range(seconds, include_current=False)
        return round(sum(b.write_n.get(db, 0) for b in bs) / seconds, 1)

    def write_summary(self) -> dict[str, dict[str, float]]:
        rate_bs = self._range(RATE_SEC, include_current=False)
        recent = self._range(SUMMARY_SEC)
        out: dict[str, dict[str, float]] = {}
        for db in WRITE_DBS:
            ms = [v for b in recent for v in b.write_ms.get(db, [])]
            out[db] = {
                "rps": round(sum(b.write_n.get(db, 0) for b in rate_bs) / RATE_SEC, 1),
                "batch_ms": round(sum(ms) / len(ms), 1) if ms else 0.0,
                "errors": sum(b.write_err.get(db, 0) for b in recent),
            }
        return out

    def read_summary(self) -> dict[str, Any]:
        rate_bs = self._range(RATE_SEC, include_current=False)
        recent = self._range(SUMMARY_SEC)
        lat = [v for b in recent for v in b.read]
        by_source = {}
        for src in READ_SOURCES:
            vals = [v for b in recent for v in b.source.get(src, [])]
            by_source[src] = {"count": len(vals), "p50_ms": percentile(vals, 50), "p95_ms": percentile(vals, 95)}
        return {
            "rps": round(sum(len(b.read) for b in rate_bs) / RATE_SEC, 1),
            "p50_ms": percentile(lat, 50),
            "p95_ms": percentile(lat, 95),
            "p99_ms": percentile(lat, 99),
            "errors": sum(b.read_errors for b in recent),
            "by_source": by_source,
        }

    def api_summary(self) -> dict[str, Any]:
        rate_bs = self._range(RATE_SEC, include_current=False)
        recent = self._range(SUMMARY_SEC)
        lat = [v for b in recent for v in b.api]
        return {
            "rps": round(sum(len(b.api) for b in rate_bs) / RATE_SEC, 1),
            "p50_ms": percentile(lat, 50),
            "p95_ms": percentile(lat, 95),
            "p99_ms": percentile(lat, 99),
            "errors": sum(b.api_errors for b in recent),
            "total": self.total_api,
        }

    def cache_summary(self) -> dict[str, Any]:
        recent = self._range(SUMMARY_SEC)
        hits = sum(b.cache_hit for b in recent)
        misses = sum(b.cache_miss for b in recent)
        return {"hits": hits, "misses": misses, "hit_rate": round(hits / (hits + misses), 3) if hits + misses else 0.0}

    def series(self, seconds: int | None = None) -> list[dict[str, Any]]:
        """Точки за останні `seconds` (за замовчуванням вікно) повних секунд, від старих до нових."""
        seconds = seconds or self.window
        now = int(time.time())
        out: list[dict[str, Any]] = []
        for sec in range(now - seconds, now):
            b = self._buckets.get(sec)
            if b is None:
                out.append({
                    "ts": sec, "write_rps": 0, "mongo_rps": 0, "elastic_rps": 0, "neo4j_rps": 0,
                    "read_rps": 0, "p50_ms": 0.0, "p95_ms": 0.0, "cache_hit_rate": 0.0,
                    "redis_p50_ms": 0.0, "elastic_p50_ms": 0.0, "mongo_p50_ms": 0.0, "neo4j_p50_ms": 0.0,
                    "errors": 0, "api_rps": 0, "api_p95_ms": 0.0,
                })
                continue
            total_cache = b.cache_hit + b.cache_miss
            out.append({
                "ts": sec,
                "write_rps": b.write_n.get("mongo", 0),
                "mongo_rps": b.write_n.get("mongo", 0),
                "elastic_rps": b.write_n.get("elastic", 0),
                "neo4j_rps": b.write_n.get("neo4j", 0),
                "read_rps": len(b.read),
                "p50_ms": percentile(b.read, 50),
                "p95_ms": percentile(b.read, 95),
                "cache_hit_rate": round(b.cache_hit / total_cache, 3) if total_cache else 0.0,
                "redis_p50_ms": percentile(b.source.get("redis", []), 50),
                "elastic_p50_ms": percentile(b.source.get("elastic", []), 50),
                "mongo_p50_ms": percentile(b.source.get("mongo", []), 50),
                "neo4j_p50_ms": percentile(b.source.get("neo4j", []), 50),
                "errors": b.read_errors + b.api_errors + sum(b.write_err.values()),
                "api_rps": len(b.api),
                "api_p95_ms": percentile(b.api, 95),
            })
        return out


# Єдиний збирач процесу
metrics = MetricsCollector()
