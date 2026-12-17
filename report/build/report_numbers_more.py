"""Тексти розділів 5.3, 5.5–5.7 з даних redis_vs_es.json, cache_refresh_500.csv, write_longrun.json."""
from __future__ import annotations

import csv

from report_numbers import DATA, _load, fmt


def _lat(d, path, layer):
    return next((r for r in d["latency"] if r["path"] == path and r["layer"] == layer), None)


def _med(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0


def search_and_cache(N) -> None:
    d = _load("redis_vs_es.json")
    if not d:
        return
    hit_srv = _lat(d, "API /search HIT → Redis", "server_took_ms")
    hit_cli = _lat(d, "API /search HIT → Redis", "client")
    miss_cli = _lat(d, "API /search MISS → ES", "client")
    rget = _lat(d, "redis GET", "direct")
    es = _lat(d, "ES _search (різні)", "direct")
    thr = {r["path"]: r for r in d["throughput"]}
    N["redis_p50"] = fmt(rget["p50_ms"], 2)
    N["es_p50"] = fmt(es["p50_ms"], 1)
    N["search_text"] = (
        "**Затримка.** Кожен шлях вимірювався послідовно (таблиця {tab:redis-es}, рисунок {fig:redis-vs-es}). "
        f"Пряме читання ключа з Redis — p50 {fmt(rget['p50_ms'], 2)} мс; пошук в Elasticsearch (щоразу новий "
        f"запит) — p50 {fmt(es['p50_ms'], 1)} мс (p95 {fmt(es['p95_ms'], 1)} мс), тобто кеш швидший приблизно "
        f"у {round(es['p50_ms'] / rget['p50_ms'], -1):.0f} разів. Через API (HTTP, валідація, серіалізація JSON) HIT "
        f"займає p50 {fmt(hit_cli['p50_ms'], 1)} мс (на сервері — {fmt(hit_srv['p50_ms'], 2)} мс), MISS із "
        f"запитом до ES — {fmt(miss_cli['p50_ms'], 1)} мс. "
        "**Пропускна здатність** (рисунок {fig:search-max}). Теоретичну межу оцінено як "
        "1000 / p50 × 32 паралельні з'єднання, практичну — виміряно за 5 с при 32 паралельних запитах. "
        f"Redis: теорія ~{fmt(thr['redis GET']['theoretical_ops_s'])} оп/с, практика "
        f"{fmt(thr['redis GET']['practical_ops_s'])} оп/с; Elasticsearch: ~"
        f"{fmt(thr['ES _search (різні)']['theoretical_ops_s'])} проти "
        f"{fmt(thr['ES _search (різні)']['practical_ops_s'])} запитів/с; API з кешем — "
        f"{fmt(thr['API /search HIT → Redis']['practical_ops_s'])} запитів/с, без кешу — "
        f"{fmt(thr['API /search MISS → ES']['practical_ops_s'])} запитів/с. Практика нижча за теорію в рази, бо "
        "паралельні запити ділять ті самі ядра CPU (клієнт, бекенд і всі БД на одній машині), а лінійна модель "
        "не враховує черг. Висновок: кеш дає виграш на порядок і в затримці, і в пропускній здатності API; "
        "вузьким місцем шляху з кешем стає вже сам бекенд (один процес Python).")
    layer = {"server_took_ms": "сервер", "client": "клієнт", "direct": "напряму"}
    N["redis_es_rows"] = [[r["path"], layer.get(r["layer"], r["layer"]), fmt(r["n"]), fmt(r["p50_ms"], 2),
                           fmt(r["p95_ms"], 2), fmt(r["p99_ms"], 2)] for r in d["latency"]]

    path = DATA / "cache_refresh_500.csv"
    if not path.exists():
        return
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    wr = [r for r in rows if r["phase"] == "writing"]
    if not wr:
        return
    ep = sorted({int(r["cache_epoch"]) for r in wr})
    miss = [r for r in wr if r["source"] != "redis"]
    hit = [r for r in wr if r["source"] == "redis"]
    dur = float(wr[-1]["t_sec"]) - float(wr[0]["t_sec"])
    N["cache_text"] = (
        "Типове питання захисту: «пишемо 500 док/с 30 секунд — що відбувається з кешем Redis?». Сценарій "
        "(`scripts/bench/redis_vs_es.py`, етап refresh): той самий пошуковий запит виконується щосекунди до, "
        f"під час (~{dur:.0f} с запису 500 док/с) і після запису (рисунок {{fig:cache-refresh}}). Ключ кешу "
        "містить номер епохи `cache:epoch`; генератор інкрементує її не частіше ніж раз на 5 с, якщо за цей "
        f"інтервал щось записав. За ~{dur:.0f} с запису епоха змінилася {len(ep) - 1} разів "
        f"({ep[0]} → {ep[-1]}); з {len(wr)} запитів {len(miss)} пішли в Elasticsearch (MISS — перший запит "
        f"після зміни епохи, медіана {fmt(_med([float(r['latency_ms']) for r in miss]), 1)} мс), решта "
        f"{len(hit)} — HIT із Redis (медіана на сервері {fmt(_med([float(r['took_ms']) for r in hit]), 2)} мс). "
        "Отже, результати пошуку відстають від записаних даних не більше ніж на 5 с (+ 2 с refresh_interval "
        "ES), а кеш і далі знімає більшість навантаження з ES. Старі ключі не видаляються явно — вони стають "
        "недосяжними і зникають за TTL (60 с), тож інвалідація коштує одну операцію INCR замість сканування "
        "ключів. Після зупинки запису епоха стабілізується, і всі повторні запити — HIT.")


def longrun(N) -> None:
    d = _load("write_longrun.json")
    if not d:
        return
    sp = fmt(d["speed"])
    N["longrun_text"] = (
        f"Тривалий тест: генератор із заданою швидкістю {sp} док/с (вище за стабільну межу, тобто в режимі "
        f"насичення) працює {d['duration_s'] / 60:.0f} хв; фактична швидкість зчитується кожні 5 с "
        "(рисунок {fig:longrun}). Середня швидкість за першу хвилину — "
        f"{fmt(d['run1_first_window_rps'])} док/с, за останню — {fmt(d['run1_last_window_rps'])} док/с "
        f"({d['run1_change_pct']:+.1f} %): **тренду до зниження за {d['duration_s'] / 60:.0f} хв немає**. Проте "
        "миттєва швидкість коливається від ~200 до ~2000 док/с з періодом у десятки секунд. Це «пилка» "
        "диска: WiredTiger раз на 60 с скидає контрольну точку (checkpoint), Elasticsearch періодично зливає "
        "сегменти, і поки диск зайнятий цим фоновим записом, fsync журналів підтвердження w:majority "
        "чекає довше. Outbox увесь час порожній — Elasticsearch і Neo4j встигають за MongoDB. "
        "Коли саме і чому швидкість почне падати при значно довшій роботі: коли індекси MongoDB перестануть "
        "уміщатися в кеш WiredTiger (на стенді 0,25 ГБ на mongod), кожна вставка почне читати сторінки "
        "B-дерева з диска; в ES — коли злиття великих сегментів займатимуть більшу частку I/O. Як уникнути: "
        "більше RAM під кеш, мінімальний набір індексів (ми прибрали текстовий індекс по description — запис "
        "зріс з 390 до 500 док/с), архівація старих даних, додаткові шарди на окремих дисках.")
    N["restart_text"] = (
        f"Після основного прогону генератор зупинено на {d['pause_s']:.0f} с і запущено знову на "
        f"{d['after_s']:.0f} с (сіра зона на рисунку {{fig:longrun}}). Генератор продовжує з offset, збереженого "
        "в Redis (`loader:offset`), тому жоден документ не записується двічі і не пропускається. Під час паузи "
        "outbox порожній — дренувати нічого. Після перезапуску швидкість за першу хвилину становить "
        f"{fmt(d['run2_first_window_rps'])} док/с — на {d['run2_vs_run1_first_pct']:.0f} % більше, ніж на "
        "старті першого прогону: за час паузи диск завершив відкладені контрольні точки і злиття сегментів, "
        "тож нові записи якийсь час не конкурують із фоновим I/O; далі швидкість повертається до того самого "
        "рівня ~1000 док/с. Отже, зупинка і перезапуск не погіршують продуктивність, а коротка пауза навіть "
        "«розвантажує» диск.")


def funnel(N) -> None:
    """Рядки таблиці воронки — ті самі значення, що на рисунку (scripts/bench/plot.py: funnel_values)."""
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "scripts" / "bench"))
    import plot  # noqa: PLC0415

    plot.P.data, plot.P.figs, plot.P.prefix = DATA, root / "report" / "figures", ""
    vals = sorted(plot.funnel_values(), key=lambda v: v["value"])
    N["funnel_rows"] = [[v["label"].replace("\n", " "), fmt(v["value"]) + (" (оцінка)" if v["estimate"] else ""),
                         v["src"]] for v in vals]
    N["funnel_neck"] = vals[0]["label"].replace("\n", " ")


def apply(N) -> None:
    search_and_cache(N)
    longrun(N)
    funnel(N)
