"""Спільні утиліти для бенчмарків BDIS Podcasts.

Використовується всіма скриптами з scripts/bench/:
  * асинхронний HTTP-клієнт до API (BASE, за замовчуванням http://localhost:8000/api);
  * перцентилі та агрегати латентності;
  * open-loop генератор навантаження з фіксованим RPS (coordinated-omission-safe:
    запити плануються на точні моменти t_i = t0 + i/rps і НЕ чекають відповіді
    попередніх; латентність рахується від запланованого моменту, тож затримки
    самого клієнта/черги теж потрапляють у вимір);
  * запис CSV/JSON у report/data/;
  * docker-хелпер (через `sg docker -c`, бо сесія користувача не має групи docker);
  * керування генератором, тіньовим читачем, зчитування /metrics/live.

Запускати з venv проєкту:  .venv/bin/python scripts/bench/<script>.py --help
"""

from __future__ import annotations

import asyncio
import csv
import grp
import json
import math
import os
import random
import re
import shlex
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

import aiohttp

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "report" / "data"
FIG_DIR = ROOT / "report" / "figures"
# Той самий корпус, що завантажує генератор (CORPUS_PATH у .env) — англомовний. Раніше тут був
# україномовний test_output.jsonl, і всі пошукові запити бенчмарків поверталися порожніми.
CORPUS = ROOT / "data_generation" / "corpus.jsonl"

DEFAULT_BASE = os.environ.get("BENCH_BASE", "http://localhost:8000/api")
DEFAULT_ES = os.environ.get("BENCH_ES", "http://localhost:9200")
DEFAULT_REDIS = os.environ.get("BENCH_REDIS", "redis://localhost:6379/0")
DEFAULT_MONGO = os.environ.get("BENCH_MONGO", "mongodb://localhost:27017")
ES_INDEX = "podcasts_episodes"
MONGO_DB = "podcasts"
MONGO_COLL = "episodes"

TOPICS = ["ml", "science", "history", "startups", "cinema"]


# --------------------------------------------------------------------------- #
# Дрібниці: лог, час, перцентилі
# --------------------------------------------------------------------------- #

def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def now() -> float:
    return time.perf_counter()


def percentile(values: Iterable[float], p: float) -> float | None:
    """Перцентиль з лінійною інтерполяцією (як numpy 'linear'). p у 0..100."""
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    if len(v) == 1:
        return v[0]
    k = (len(v) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return v[lo]
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def rnd(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(float(x), nd)


def mean(values: Iterable[float]) -> float | None:
    v = [x for x in values if x is not None]
    return statistics.fmean(v) if v else None


def stdev(values: Iterable[float]) -> float | None:
    v = [x for x in values if x is not None]
    return statistics.stdev(v) if len(v) > 1 else (0.0 if v else None)


@dataclass
class LatencyStats:
    count: int = 0
    ok: int = 0
    errors: int = 0
    error_rate: float = 0.0
    p50: float | None = None
    p95: float | None = None
    p99: float | None = None
    max: float | None = None
    mean: float | None = None

    @classmethod
    def of(cls, latencies_ok: list[float], errors: int = 0) -> "LatencyStats":
        n = len(latencies_ok) + errors
        return cls(
            count=n,
            ok=len(latencies_ok),
            errors=errors,
            error_rate=rnd(errors / n, 4) if n else 0.0,
            p50=rnd(percentile(latencies_ok, 50)),
            p95=rnd(percentile(latencies_ok, 95)),
            p99=rnd(percentile(latencies_ok, 99)),
            max=rnd(max(latencies_ok) if latencies_ok else None),
            mean=rnd(mean(latencies_ok)),
        )


# --------------------------------------------------------------------------- #
# Запис результатів
# --------------------------------------------------------------------------- #

def out_path(name: str, out_dir: Path | None = None) -> Path:
    d = Path(out_dir) if out_dir else DATA_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d / name


def write_csv(name: str, rows: list[dict], out_dir: Path | None = None) -> Path:
    p = out_path(name, out_dir)
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_val(r.get(k)) for k in cols})
    log(f"записано {p.relative_to(ROOT) if p.is_relative_to(ROOT) else p} ({len(rows)} рядків)")
    return p


def _csv_val(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if v is None:
        return ""
    return v


def write_json(name: str, obj: Any, out_dir: Path | None = None) -> Path:
    p = out_path(name, out_dir)
    with p.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=_json_default)
    log(f"записано {p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}")
    return p


def _json_default(o: Any) -> Any:
    if hasattr(o, "__dataclass_fields__"):
        return asdict(o)
    return str(o)


def read_csv(path: Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def print_table(rows: list[dict], cols: list[str] | None = None, title: str | None = None) -> None:
    """Короткий текстовий звіт у консоль."""
    if not rows:
        print("(порожньо)")
        return
    cols = cols or list(rows[0].keys())
    cells = [[("" if r.get(c) is None else str(r.get(c))) for c in cols] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(cols)]
    if title:
        print(f"\n== {title} ==")
    print("  ".join(c.rjust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for row in cells:
        print("  ".join(v.rjust(w) for v, w in zip(row, widths)))
    print()


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

class Client:
    """Тонка обгортка над aiohttp.ClientSession (у ~10× швидша за httpx при сотнях
    паралельних запитів — важливо, щоб генератор навантаження не став вузьким місцем)."""

    def __init__(self, base: str, timeout: float = 10.0, max_conn: int = 1000):
        self.base_url = base.rstrip("/")
        self.timeout = timeout
        self.max_conn = max_conn
        self._session: aiohttp.ClientSession | None = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=self.max_conn, ttl_dns_cache=300),
                timeout=aiohttp.ClientTimeout(total=self.timeout))
        return self._session

    async def aclose(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def __aenter__(self) -> "Client":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()


def make_client(base: str, timeout: float = 10.0, max_conn: int = 1000) -> Client:
    return Client(base, timeout, max_conn)


@dataclass
class Resp:
    status: int  # 0 = мережева помилка / таймаут
    data: Any
    ms: float  # латентність клієнта (від відправки до кінця відповіді)
    server_ms: float | None = None  # заголовок X-Response-Time
    error: str | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400


def _params(params: dict | None) -> dict | None:
    if not params:
        return None
    return {k: (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in params.items() if v is not None}


async def call(client: Client, method: str, path: str, *, json_body: Any = None,
               params: dict | None = None, timeout: float | None = None) -> Resp:
    t0 = now()
    try:
        s = await client.session()
        url = path if path.startswith("http") else client.base_url + path
        kw: dict[str, Any] = {}
        if timeout is not None:
            kw["timeout"] = aiohttp.ClientTimeout(total=timeout)
        if json_body is not None:
            kw["json"] = json_body
        async with s.request(method, url, params=_params(params), **kw) as r:
            raw = await r.read()
            status = r.status
            srv = r.headers.get("x-response-time")
        ms = (now() - t0) * 1000
        try:
            data = json.loads(raw) if raw else None
        except Exception:
            data = raw.decode("utf-8", "replace")
        try:
            srv_ms = float(re.sub(r"[^0-9.]", "", srv)) if srv else None
        except ValueError:
            srv_ms = None
        return Resp(status, data, ms, srv_ms)
    except Exception as e:  # noqa: BLE001 — бенчмарк має пережити будь-яку помилку
        return Resp(0, None, (now() - t0) * 1000, None, f"{type(e).__name__}: {e}")


async def get_json(client: Client, path: str, params: dict | None = None,
                   timeout: float | None = None) -> Any:
    r = await call(client, "GET", path, params=params, timeout=timeout)
    return r.data if r.ok else None


async def post_json(client: Client, path: str, body: Any = None,
                    timeout: float | None = None) -> Any:
    r = await call(client, "POST", path, json_body=body if body is not None else {}, timeout=timeout)
    return r.data if r.ok else None


async def check_api(client: Client) -> None:
    r = await call(client, "GET", "/health", timeout=5)
    if not r.ok:
        log(f"API недоступне ({client.base_url}/health → {r.status} {r.error or ''}). Перевірте --base.")
        sys.exit(2)


# --------------------------------------------------------------------------- #
# Генератор, тіньовий читач, метрики
# --------------------------------------------------------------------------- #

async def gen_status(client: Client) -> dict:
    return await get_json(client, "/generator/status", timeout=5) or {}


async def gen_set_speed(client: Client, speed: int) -> None:
    await post_json(client, "/generator/speed", {"speed": int(speed)}, timeout=10)


async def gen_start(client: Client, speed: int | None = None) -> dict:
    if speed is not None:
        await gen_set_speed(client, speed)
    return await post_json(client, "/generator/start", timeout=10) or {}


async def gen_stop(client: Client) -> dict:
    return await post_json(client, "/generator/stop", timeout=30) or {}


async def shadow_set(client: Client, rps: float, repeat_ratio: float = 0.2) -> dict:
    return await post_json(client, "/shadow", {"rps": rps, "repeat_ratio": repeat_ratio}, timeout=10) or {}


async def metrics_live(client: Client, timeout: float = 3.0) -> dict | None:
    return await get_json(client, "/metrics/live", timeout=timeout)


def flat_metrics(m: dict | None) -> dict:
    """Плоский словник з /metrics/live (без series) для CSV."""
    if not m:
        return {}
    w = m.get("write") or {}
    pdb = w.get("per_db") or {}
    ob = w.get("outbox") or {}
    rd = m.get("read") or {}
    ca = m.get("cache") or {}
    pr = m.get("process") or {}
    out = {
        "gen_running": w.get("running"),
        "target_rps": w.get("target_rps"),
        "write_rps": w.get("actual_rps"),
        "total_written": w.get("total_written"),
        "paused_reason": w.get("paused_reason"),
        "outbox_elastic": ob.get("elastic"),
        "outbox_neo4j": ob.get("neo4j"),
        "read_rps": rd.get("rps"),
        "read_p50_ms": rd.get("p50_ms"),
        "read_p95_ms": rd.get("p95_ms"),
        "read_p99_ms": rd.get("p99_ms"),
        "read_errors": rd.get("errors"),
        "cache_hit_rate": ca.get("hit_rate"),
        "cache_epoch": ca.get("epoch"),
        "cpu_percent": pr.get("cpu_percent"),
        "rss_mb": pr.get("rss_mb"),
    }
    for db in ("mongo", "elastic", "neo4j"):
        d = pdb.get(db) or {}
        out[f"{db}_rps"] = d.get("rps")
        out[f"{db}_batch_ms"] = d.get("batch_ms")
        out[f"{db}_errors"] = d.get("errors")
    return out


async def wait_until(pred: Callable[[], Awaitable[bool]], timeout: float, interval: float = 1.0,
                     desc: str = "") -> bool:
    """Чекає, поки асинхронний предикат стане True. Повертає False при таймауті."""
    t_end = now() + timeout
    while now() < t_end:
        try:
            if await pred():
                return True
        except Exception:
            pass
        await asyncio.sleep(interval)
    if desc:
        log(f"таймаут ({timeout:.0f} с) очікування: {desc}")
    return False


async def wait_outbox_drained(client: Client, timeout: float = 300) -> bool:
    async def drained() -> bool:
        m = await metrics_live(client)
        ob = ((m or {}).get("write") or {}).get("outbox") or {}
        return (ob.get("elastic") or 0) == 0 and (ob.get("neo4j") or 0) == 0
    return await wait_until(drained, timeout, 1.0, "outbox → 0")


async def wait_generator_stopped(client: Client, timeout: float = 60) -> bool:
    async def stopped() -> bool:
        return not (await gen_status(client)).get("running", False)
    return await wait_until(stopped, timeout, 0.5, "генератор зупинився")


# --------------------------------------------------------------------------- #
# Docker
# --------------------------------------------------------------------------- #

def _in_docker_group() -> bool:
    try:
        gid = grp.getgrnam("docker").gr_gid
    except KeyError:
        return False
    return gid in os.getgroups()


def docker(args: str, timeout: float = 120) -> tuple[int, str]:
    """Виконує `docker <args>`. Якщо поточний процес не в групі docker —
    через `sg docker -c "docker ..."` (як потрібно на ноутбуці автора)."""
    cmd = f"docker {args}"
    if _in_docker_group() or os.environ.get("BENCH_DOCKER_DIRECT"):
        full = shlex.split(cmd)
    else:
        full = ["sg", "docker", "-c", cmd]
    try:
        p = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


async def docker_async(args: str, timeout: float = 120) -> tuple[int, str]:
    return await asyncio.to_thread(docker, args, timeout)


# --------------------------------------------------------------------------- #
# Словник запитів для пошуку (слова з корпусу, латиниця або кирилиця)
# --------------------------------------------------------------------------- #

_WORD_RE = re.compile(r"[a-zа-щьюяґєіїʼ']{4,}", re.IGNORECASE)
_STOP = {"this", "that", "with", "from", "into", "what", "about", "episode", "today", "where", "when",
         "their", "there", "these", "those", "which", "will", "have", "more", "part", "time", "also",
         "description", "timestamps", "links", "sources", "studio", "main", "theme", "plenty", "attention",
         "goes", "focuses", "world", "concepts", "covered", "discuss", "examples", "practice", "hands"}


def load_vocabulary(path: Path = CORPUS, limit_lines: int = 10000, min_count: int = 2) -> list[str]:
    """Слова з title/show_title/description корпусу (≥4 літер, зустрічаються ≥ min_count разів, без
    службових слів шаблону опису) — щоб запити знаходили реальні документи."""
    from collections import Counter

    c: Counter[str] = Counter()
    try:
        with Path(path).open(encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i >= limit_lines:
                    break
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                text = f"{d.get('title', '')} {d.get('show_title', '')} {d.get('description', '')}"
                for w in _WORD_RE.findall(text):
                    w = w.lower().strip("'ʼ")
                    if w not in _STOP:
                        c[w] += 1
    except FileNotFoundError:
        pass
    words = [w for w, n in c.items() if n >= min_count and len(w) >= 4]
    if len(words) < 20:  # запасний словник
        words += ["машинне", "навчання", "історія", "наука", "космос", "стартап", "кіно", "нейронні",
                  "мережі", "дані", "фізика", "біологія", "інвестиції", "режисер", "фільм", "війна",
                  "імперія", "алгоритми", "моделі", "продукт", "команда", "відкриття", "всесвіт"]
    return sorted(set(words))


class QueryPool:
    """Генерує 2-слівні запити з контрольованою часткою повторів.

    repeat_ratio — ймовірність повторити вже виданий запит (кеш HIT, якщо не протух),
    інакше — новий унікальний (з точністю до нормалізації: множина слів) запит.
    """

    def __init__(self, vocab: list[str], repeat_ratio: float = 0.2, seed: int | None = None):
        self.vocab = vocab
        self.repeat_ratio = repeat_ratio
        self.rng = random.Random(seed)
        self.issued: list[str] = []
        self.seen: set[frozenset[str]] = set()

    def fresh(self) -> str:
        for _ in range(1000):
            a, b = self.rng.sample(self.vocab, 2)
            key = frozenset((a, b))
            if key not in self.seen:
                self.seen.add(key)
                q = f"{a} {b}"
                self.issued.append(q)
                return q
        # словник вичерпано — додаємо третє слово
        q = " ".join(self.rng.sample(self.vocab, 3))
        self.issued.append(q)
        return q

    def next(self) -> tuple[str, bool]:
        if self.issued and self.rng.random() < self.repeat_ratio:
            return self.rng.choice(self.issued), True
        return self.fresh(), False


async def sample_episode_ids(client: Client, n: int = 300, page_size: int = 100) -> list[dict]:
    """Список {episode_id, show_id} через GET /episodes (кілька випадкових сторінок)."""
    first = await get_json(client, "/episodes", {"page": 1, "page_size": page_size}, timeout=30)
    if not first:
        return []
    items = list(first.get("items") or [])
    pages = int(first.get("pages") or 1)
    rng = random.Random(1)
    for p in rng.sample(range(2, pages + 1), min(max(0, pages - 1), max(0, n // page_size))):
        d = await get_json(client, "/episodes", {"page": p, "page_size": page_size}, timeout=30)
        if d:
            items += d.get("items") or []
        if len(items) >= n:
            break
    return [{"episode_id": i["episode_id"], "show_id": i.get("show_id", "")} for i in items[:n]]


# --------------------------------------------------------------------------- #
# Open-loop навантаження
# --------------------------------------------------------------------------- #

@dataclass
class Sample:
    kind: str  # search / episode / list / graph / ...
    sched: float  # запланований момент (perf_counter, с)
    sent: float  # фактичний момент відправки
    done: float  # момент завершення
    status: int
    server_ms: float | None = None
    source: str | None = None  # для пошуку: redis / elastic / mongo-fallback
    error: str | None = None

    @property
    def latency_ms(self) -> float:  # від запланованого моменту (CO-safe)
        return (self.done - self.sched) * 1000

    @property
    def service_ms(self) -> float:  # від фактичної відправки
        return (self.done - self.sent) * 1000

    @property
    def lag_ms(self) -> float:  # запізнення клієнта з відправкою
        return (self.sent - self.sched) * 1000

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400


RequestFn = Callable[[int], Awaitable[tuple[str, Resp]]]


async def run_open_loop(rps: float, duration: float, make_request: RequestFn, *,
                        max_inflight: int = 4000, grace: float = 10.0) -> tuple[list[Sample], dict]:
    """Відправляє запити з фіксованою частотою `rps` протягом `duration` секунд.

    Розклад жорсткий: i-й запит запланований на t0 + i/rps. Цикл не чекає відповідей
    (кожен запит — окрема задача), отже повільні відповіді не зменшують подане
    навантаження (немає coordinated omission). Якщо в польоті > max_inflight
    запитів, новий запит фіксується як помилка 'client-overload' (клієнт не встиг).
    Після завершення розкладу чекаємо незавершені запити до `grace` секунд;
    решта — помилка 'timeout'.
    """
    samples: list[Sample] = []
    inflight: set[asyncio.Task] = set()
    n_total = int(round(rps * duration))
    interval = 1.0 / rps
    t0 = now() + 0.05

    async def one(i: int, sched: float) -> None:
        sent = now()
        try:
            kind, r = await make_request(i)
            samples.append(Sample(kind, sched, sent, now(), r.status, r.server_ms,
                                  (r.data or {}).get("source") if isinstance(r.data, dict) else None,
                                  r.error))
        except Exception as e:  # noqa: BLE001
            samples.append(Sample("unknown", sched, sent, now(), 0, error=str(e)))

    for i in range(n_total):
        sched = t0 + i * interval
        delay = sched - now()
        if delay > 0:
            await asyncio.sleep(delay)
        if len(inflight) >= max_inflight:
            samples.append(Sample("overload", sched, now(), now(), 0, error="client-overload"))
            continue
        t = asyncio.create_task(one(i, sched))
        inflight.add(t)
        t.add_done_callback(inflight.discard)

    t_sched_end = now()
    if inflight:
        done, pending = await asyncio.wait(set(inflight), timeout=grace)
        for t in pending:
            t.cancel()
        n_pending = len(pending)
    else:
        n_pending = 0
    for _ in range(n_pending):
        samples.append(Sample("timeout", t_sched_end, t_sched_end, now(), 0, error="timeout"))
    meta = {
        "scheduled": n_total,
        "wall_s": round(now() - t0, 3),
        "schedule_s": round(t_sched_end - t0, 3),
        "pending_at_end": n_pending,
    }
    return samples, meta


def summarize_samples(samples: list[Sample], duration: float) -> dict:
    ok = [s for s in samples if s.ok]
    lat = [s.latency_ms for s in ok]
    st = LatencyStats.of(lat, len(samples) - len(ok))
    srv = [s.server_ms for s in ok if s.server_ms is not None]
    d = asdict(st)
    # пропускна здатність = успішні відповіді / реальний час (від першого запланованого запиту до
    # останньої відповіді): якщо система відстає, відповіді «розтягуються» і achieved < offered
    wall = (max(s.done for s in samples) - min(s.sched for s in samples)) if samples else 0
    d.update({
        "achieved_rps": rnd(len(ok) / max(duration, wall) if duration else 0, 1),
        "wall_s": rnd(wall, 2),
        "service_p50": rnd(percentile([s.service_ms for s in ok], 50)),
        "service_p95": rnd(percentile([s.service_ms for s in ok], 95)),
        "server_p50": rnd(percentile(srv, 50)),
        "server_p95": rnd(percentile(srv, 95)),
        "client_lag_p95": rnd(percentile([s.lag_ms for s in samples], 95)),
        "status_5xx": sum(1 for s in samples if s.status >= 500),
        "status_4xx": sum(1 for s in samples if 400 <= s.status < 500),
        "net_errors": sum(1 for s in samples if s.status == 0),
    })
    return d


def run(coro) -> Any:
    """asyncio.run з uvloop (якщо встановлено) — менше накладних витрат клієнта."""
    try:
        import uvloop
        return uvloop.run(coro)
    except ImportError:
        return asyncio.run(coro)


def parse_list(s: str, typ: Callable = int) -> list:
    return [typ(x) for x in str(s).replace(";", ",").split(",") if x.strip()]


def parse_mix(s: str) -> dict[str, float]:
    out = {}
    for part in s.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = float(v)
    tot = sum(out.values()) or 1.0
    return {k: v / tot for k, v in out.items()}


def add_common_args(ap) -> None:
    ap.add_argument("--base", default=DEFAULT_BASE, help="базовий URL API (default %(default)s)")
    ap.add_argument("--out-dir", default=None, help="куди писати результати (default report/data)")
    ap.add_argument("--quick", action="store_true", help="короткий прогін (для перевірки скрипта)")


def env_info(args) -> dict:
    return {
        "base": args.base,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "platform": f"{os.uname().sysname} {os.uname().machine}",   # без імені хоста: дані публікуються
        "cpu_count": os.cpu_count(),
        "argv": sys.argv[1:],
    }
