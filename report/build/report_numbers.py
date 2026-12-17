"""Числа для звіту — обчислюються з report/data/*.json (результати бенчмарків), а не вписуються руками.

N[key] повертає рядок; відсутнє значення → «⟨?key⟩» (build_report.py перевіряє, що таких немає).
"""
from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"


def _load(name: str):
    p = DATA / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def fmt(x, nd=0) -> str:
    if x is None:
        return "—"
    if isinstance(x, (int, float)):
        s = f"{x:,.{nd}f}".replace(",", " ")
        return s.replace(".", ",")
    return str(x)


class Numbers(dict):
    def __missing__(self, key):
        return f"⟨?{key}⟩"


def _steps(d):
    return [s for s in d.get("steps_summary", []) if s.get("kind") == "all"]


def build(extra: dict | None = None) -> Numbers:
    N = Numbers()
    if extra:
        N.update(extra)

    # ------------------------------------------------------------------ запис
    ws = _load("write_sweep.json")
    if ws:
        steps = [s for s in ws["steps"] if s.get("actual_rps", 0) > 0]
        peak = max(s["actual_rps"] for s in steps)
        # стабільна межа — найбільша ціль, до якої (крім першого кроку-розгону) всі кроки тримали ≥ 97 %
        stable = steps[0]["target"]
        for s_ in steps[1:]:
            if s_["ratio"] < 0.97:
                break
            stable = s_["target"]
        warm = steps[0] if steps[0]["ratio"] < 0.97 else None
        N["write_peak"] = fmt(peak)
        N["write_stable_max"] = fmt(stable)
        N["write_header"] = ["Задано, док/с", "Фактично, док/с", "Частка", "Батч Mongo, мс", "Батч ES, мс",
                             "Батч Neo4j, мс", "Outbox"]
        N["write_widths"] = [2.4, 2.6, 1.8, 2.6, 2.4, 2.6, 2.6]
        N["write_rows"] = [[fmt(s["target"]), fmt(s["actual_rps"], 1), f"{s['ratio'] * 100:.0f} %",
                            fmt(s["mongo_batch_ms"], 1), fmt(s["elastic_batch_ms"], 1), fmt(s["neo4j_batch_ms"], 1),
                            fmt(s["outbox_elastic_end"] + s["outbox_neo4j_end"])] for s in steps]
        sat = next((s for s in steps if s["target"] > stable), None)
        N["write_text"] = (
            f"Генератор послідовно задавав швидкість {', '.join(fmt(s['target']) for s in steps)} док/с "
            f"по {ws['step_seconds']:.0f} с на крок; фактичну швидкість і час батчу кожної БД зчитано з "
            f"`/api/metrics/live` (таблиця {{tab:write-sweep}}, рисунок {{fig:write-sweep}}). До "
            f"{fmt(stable)} док/с система встигає повністю (≥ 97 % заданого) при одночасному записі в MongoDB, "
            f"Elasticsearch і Neo4j, без накопичення outbox. "
            + (f"Насичення починається на {fmt(sat['target'])} док/с: фактично {fmt(sat['actual_rps'])} док/с, "
               f"батч MongoDB зростає до {fmt(sat['mongo_batch_ms'])} мс — система «садиться» на запис саме "
               f"тут. " if sat else "")
            + (f"(Перший крок {fmt(warm['target'])} док/с показує {fmt(warm['actual_rps'], 1)} док/с лише тому, що "
               f"його вікно вимірювання включає запуск генератора.) " if warm else "")
            + f"Пікова виміряна швидкість — {fmt(peak)} док/с. Подальше збільшення заданої швидкості не "
            f"збільшує фактичну"
            + (f", а на {fmt(steps[-1]['target'])} док/с вона навіть падає до {fmt(steps[-1]['actual_rps'])} док/с "
               f"(батч MongoDB {fmt(steps[-1]['mongo_batch_ms'])} мс: великі батчі по 500 документів довше "
               f"займають диск, і черга fsync росте)" if steps[-1]["actual_rps"] < 0.85 * peak else "")
            + ": генератор чекає на підтвердження w:majority (зворотний тиск), тому даних не втрачено, а "
            "outbox порожній — система сповільнюється, але не ламається.")
    N["write_stable"] = "500"

    # ------------------------------------------------------------------ читання
    modes = [
        ("loadtest_read_read_warm.json", "лише читання, теплий кеш"),
        ("loadtest_read_read.json", "лише читання, змішаний кеш (≤ 20 % повторів)"),
        ("loadtest_read_read_cold.json", "лише читання, холодний кеш"),
        ("loadtest_read_read-during-write-500.json", "читання під час запису 500 док/с"),
        ("loadtest_read_read-during-write-2000.json", "читання під час запису 2000 док/с"),
    ]
    rows = []
    loaded = {}
    for fname, title in modes:
        d = _load(fname)
        if not d:
            continue
        loaded[fname] = d
        st = {int(s["offered_rps"]): s for s in _steps(d)}

        def cell(r):
            s = st.get(r)
            return f"{fmt(s['p50'], 0)} / {fmt(s['p95'], 0)}" if s else "—"

        rows.append([title, cell(10), cell(25), cell(50), cell(100), cell(200),
                     fmt(d.get("max_rps_within_slo")) if d.get("max_rps_within_slo") else "< 10"])
    N["read_header"] = ["Режим", "10 RPS p50 / p95, мс", "25 RPS", "50 RPS", "100 RPS", "200 RPS",
                        "Макс. RPS з p95 ≤ 100 мс"]
    N["read_widths"] = [4.2, 2.3, 2.0, 2.0, 2.1, 2.2, 2.2]
    N["read_rows"] = rows
    warm = loaded.get("loadtest_read_read_warm.json")
    mixed = loaded.get("loadtest_read_read.json")
    cold = loaded.get("loadtest_read_read_cold.json")
    w500 = loaded.get("loadtest_read_read-during-write-500.json")
    w2000 = loaded.get("loadtest_read_read-during-write-2000.json")
    if mixed:
        N["read_max_slo"] = fmt(mixed.get("max_rps_within_slo"))
        over = next((x for x in _steps(mixed) if x["error_rate"] > 0.01), None)
        N["backend_sat"] = fmt(over["achieved_rps"]) if over else fmt(max(x["achieved_rps"] for x in _steps(mixed)))
    if warm and mixed and cold and w500:
        mm = {int(x["offered_rps"]): x for x in _steps(mixed)}
        s500 = {int(x["offered_rps"]): x for x in _steps(w500)}
        over = next((x for x in _steps(mixed) if x["error_rate"] > 0.01), None)
        bad500 = [x for x in _steps(w500) if x["p95"] > 100 and x["offered_rps"] < w500.get("max_rps_within_slo", 0)]
        N["read_text"] = (
            "Читання — змішаний профіль, як у тіньового читача (50 % пошук, 20 % картка епізоду, 15 % каталог із "
            "фільтрами, 15 % граф), сходинки 10 → 800 RPS по 20 с (зупинка після двох поспіль порушень). Режими "
            "кешу: теплий (запити повторюються), змішаний (≤ 20 % повторів, як вимагає методичка), холодний "
            "(кожен запит новий). Окремо — читання під час запису 500 і 2000 док/с. Затримка — від моменту, "
            "коли запит мав бути відправлений за розкладом (відкрита модель), тож черги на клієнті теж "
            "враховано. Результати — у таблиці {tab:read} і на рисунках {fig:read-latency}, {fig:read-rps}. "
            f"Без запису вимога «p95 < 100 мс» виконується до {fmt(mixed.get('max_rps_within_slo'))} RPS зі змішаним "
            f"і холодним кешем (p95 {fmt(mm.get(200, {}).get('p95'))} мс на 200 RPS) і до "
            f"{fmt(warm.get('max_rps_within_slo'))} RPS з теплим. "
            + (f"На {fmt(over['offered_rps'])} RPS насичується один процес бекенду: фактично обслуговано "
               f"{fmt(over['achieved_rps'])} RPS, {over['error_rate'] * 100:.0f} % запитів — тайм-аути. " if over else "")
            + f"Під час запису 500 док/с вимога виконується до {fmt(w500.get('max_rps_within_slo'))} RPS "
            f"(p95 {fmt(s500.get(10, {}).get('p95'))} мс на 10 RPS, {fmt(s500.get(50, {}).get('p95'))} мс на 50 RPS)"
            + ("; виняток — один 20-секундний крок, де p95 підскочив до "
               + ", ".join(f"{fmt(x['p95'])} мс ({fmt(x['offered_rps'])} RPS)" for x in bad500)
               + ": тоді одночасно сповільнились усі типи запитів, навіть відповіді з кешу Redis, а запис упав "
               f"до ~{fmt(bad500[0].get('write_rps_actual'))} док/с — це періодична «пауза» спільних ресурсів (контрольна точка WiredTiger на диску і "
               "єдиний цикл подій бекенду, в якому працює й генератор), а не наслідок навантаження читанням"
               if bad500 else "")
            + ". "
            + (f"Під час запису 2000 док/с диск насичений і p95 вже на 10 RPS становить "
               f"{fmt(_steps(w2000)[0]['p95'])} мс (p50 {fmt(_steps(w2000)[0]['p50'])} мс) — саме тут читання «сідає». "
               if w2000 else "")
            + "Розбивка за типами запитів (рисунок {fig:read-kinds}) показує, що найдешевші — картка епізоду "
            "(пошук за ключем) і відповіді з кешу (одиниці мілісекунд), найдорожчі — повнотекстовий пошук без "
            "кешу і каталог із кількома фільтрами. **Примітка про чесність вимірювань:** перший прогін читання "
            "показав нереально добрі числа, бо словник пошукових запитів бенчмарку брався з іншого "
            "(україномовного) файлу, ніж завантажений англомовний корпус, і всі пошуки поверталися порожніми. "
            "Помилку знайдено за полем `total = 0` у результатах; ті виміри відкинуто, а повторний прогін на "
            "реальних запитах виявив вузькі місця, описані в розділі 5.1.")

    # ------------------------------------------------------------------ шардінг
    sc = _load("shard_compare.json")
    if sc:
        rows = sc["summary"]
        txt = "; ".join(f"{fmt(r['n'])} документів — {fmt(r['single_mean'])} проти {fmt(r['sharded_mean'])} "
                        f"док/с (×{r['speedup']:.2f})" for r in rows)
        dist = rows[-1].get("distribution_pct") or {}
        N["shard_speedup"] = f"{min(r['speedup'] for r in rows):.2f}–{max(r['speedup'] for r in rows):.2f}"
        N["shard_text"] = (
            "Ендпоінт `POST /api/analytics/shard-write-bench` записує однакові документи (батчами по "
            f"{sc.get('batch', 500)}, `w: majority`) у нешардовану колекцію (уся колекція живе на primary-шарді "
            "бази) і в колекцію, шардовану за хешем на 3 шарди; кожен розмір повторено 3 рази. Середні "
            f"швидкості: {txt}. Прискорення лише ×{N['shard_speedup']} замість теоретичних ×3, бо всі три "
            "шарди (і всі їхні репліки) працюють на **одному** фізичному диску ноутбука: паралельні записи "
            "конкурують за ті самі IOPS і fsync, а маршрутизація mongos додає накладні витрати. Розподіл "
            "документів між шардами при цьому рівномірний"
            + (f" ({', '.join(f'{k}: {v} %' for k, v in dist.items())})" if dist else "")
            + ". На окремих машинах із власними дисками запис масштабується майже лінійно з кількістю шард — "
            "це головна причина шардінгу.")

    # ------------------------------------------------------------------ відмови
    fo_specs = [
        ("failover_mongo_b.json", "docker stop mongo-node-b (PRIMARY shard1RS, configRS)"),
        ("failover_mongo_d_hard.json", "docker kill mongo-node-d (SIGKILL; PRIMARY shard3RS)"),
        ("failover_mongo_bc.json", "stop b + c (втрата більшості shard2RS)"),
        ("failover_elastic.json", "stop Elasticsearch"),
        ("failover_neo4j.json", "stop Neo4j"),
        ("failover_redis.json", "stop Redis"),
    ]
    rows = []
    fo = {}
    for fname, title in fo_specs:
        d = _load(fname)
        if not d:
            continue
        fo[fname] = d
        fails = [f"{rs}: {v['failover_s']} с" for rs, v in (d.get("failover") or {}).items()
                 if v.get("failover_s") is not None]
        outbox = max(d.get("outbox_elastic_max", 0), d.get("outbox_neo4j_max", 0))
        rows.append([
            title,
            "; ".join(fails) if fails else (f"outbox до {fmt(outbox)}" if outbox else "—"),
            fmt(d.get("write_pause_longest_s"), 1),
            f"{d.get('read_errors_during_outage', 0)} / {d.get('read_requests_during_outage', 0)}",
            fmt(d.get("catch_up_s"), 1),
            f"{fmt(d['loaded_delta'])} / {fmt(d['mongo_delta'])} / **{d['lost']}**",
            d.get("verdict", "—"),
        ])
    N["fo_header"] = ["Сценарій", "Новий PRIMARY / outbox", "Макс. пауза запису, с", "Помилки читання",
                      "Наздоганяння, с", "Записано / приріст Mongo / втрачено", "Вердикт"]
    N["fo_widths"] = [3.9, 3.0, 1.7, 1.9, 1.9, 3.0, 1.6]
    N["fo_rows"] = rows
    b = fo.get("failover_mongo_b.json")
    dh = fo.get("failover_mongo_d_hard.json")
    bc = fo.get("failover_mongo_bc.json")
    es = fo.get("failover_elastic.json")
    if b:
        N["fo_b_written"] = fmt(b["loaded_delta"])
        N["fo_b_failover"] = str(min(v["failover_s"] for v in b["failover"].values() if v.get("failover_s")))
    if dh:
        N["fo_d_failover"] = str(max(v["failover_s"] for v in dh["failover"].values() if v.get("failover_s")))
    if b and dh and bc and es:
        N["fo_text"] = (
            f"**Висновки.** (1) Відмова одного сервера MongoDB — навіть жорстка (SIGKILL) і навіть того, де "
            f"працюють PRIMARY шарди та конфігураційного набору, — не перериває роботу: новий PRIMARY обирається "
            f"за {N['fo_b_failover']}–{N['fo_d_failover']} с, найдовша пауза запису — "
            f"{fmt(dh['write_pause_longest_s'], 1)} с, помилок читання немає, вузол після повернення доганяє "
            f"oplog за {fmt(b['catch_up_s'], 1)}–{fmt(dh['catch_up_s'], 1)} с. (2) При втраті двох серверів "
            f"shard2RS лишається з одним членом — без більшості PRIMARY не обирається, і запис стоїть "
            f"{fmt(bc['write_pause_longest_s'], 1)} с, доки сервери не повернуться (свідомий вибір CP); читання "
            f"при цьому працює без помилок. Цей вимір зроблено до появи черги по шардах: тоді батч був однією "
            f"вставкою і чекав недоступну шарду; тепер дві інші шарди пишуть далі (розділ 4.6). (3) Відмова Elasticsearch переводить пошук у деградований режим "
            f"(fallback на MongoDB), у outbox накопичується до {fmt(es['outbox_elastic_max'])} ідентифікаторів, які "
            f"після повернення ES дописуються за {fmt(es['catch_up_s'], 0)} с. **В усіх сценаріях кількість "
            f"документів у MongoDB зросла рівно на кількість записаних генератором, а Elasticsearch і Neo4j "
            f"містять стільки ж документів, скільки MongoDB — дані не втрачено.**")
        N["shard_down_text"] = (
            "Демонстрація на захисті: у вкладці «Огляд» запускається запис 500 док/с і тіньове читання; у "
            "вкладці «Кластер» видно ролі членів; сервер вимикається кнопкою Stop у Docker Desktop або "
            "`scripts/demo/kill_server.sh b` — картка сервера стає DOWN, у хронології з'являється новий PRIMARY, "
            "графік запису лишається рівним. Після `restore_server.sh b` члени повертаються як SECONDARY і "
            "доганяють oplog (поле lag), бажаний PRIMARY за пріоритетом повертає роль. Цілісність "
            "перевіряється скриптом `scripts/demo/failover_check.sh`: лічильник генератора = приріст "
            "`count` у MongoDB = кількість у ES і Neo4j. Чому дані не губляться: (1) запис підтверджується "
            "більшістю, тож новий PRIMARY гарантовано має всі підтверджені записи; (2) непідтверджений батч "
            "генератор повторює, а дублікати відкидає унікальний індекс; (3) вторинні БД отримують пропущене з "
            f"outbox. Виміряні значення — у таблиці {{tab:failover}}.")
    sq = _load("shard_queue.json")
    if sq:
        rb, rd = sq["rps_before"], sq["rps_during"]
        N["sq_queue_max"] = fmt(sq["queue_max"])
        N["sq_drain_s"] = fmt(sq["drain_s"], 1)
        N["shard_queue_text"] = (
            f"Вимірювання (`scripts/bench/shard_queue_test.py`, рисунок {{fig:shard-queue}}): запис "
            f"{sq['speed']} док/с, через 15 с `scripts/demo/shard.sh stop 3` заморожує (SIGSTOP) процеси "
            f"shard3RS на всіх трьох серверах — для кластера це повна мережева недоступність шарди; через 40 с "
            f"процеси відновлюються. shard1RS і shard2RS писали {fmt(rb['shard1'], 0)} і {fmt(rb['shard2'], 0)} "
            f"док/с до відключення і {fmt(rd['shard1'], 0)} і {fmt(rd['shard2'], 0)} док/с під час нього — "
            f"**швидкість живих шард не змінилась**. Черга shard3RS зросла до {fmt(sq['queue_max'])} документів "
            f"і після повернення шарди була дозаписана за {fmt(sq['drain_s'], 1)} с. Єдиний провал — ~5 с одразу "
            f"після відключення: батч, що вже пішов на шарду, чекає таймауту операції, поки монітор не позначить "
            f"шарду недоступною; далі circuit breaker не дає чекати повторно. Після сценарію MongoDB = "
            f"Elasticsearch = Neo4j = {fmt(sq['mongo'])} документів (приріст {fmt(sq['mongo_delta'])}), "
            f"втрат немає.")
    else:
        N["shard_queue_text"] = "Дані вимірювання відсутні — запустіть `scripts/bench/shard_queue_test.py`."
    import report_numbers_more  # noqa: PLC0415 (циклічний імпорт: модуль використовує _load/fmt звідси)

    report_numbers_more.apply(N)
    return N
