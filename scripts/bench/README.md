# Бенчмарки BDIS Podcasts (`scripts/bench/`)

Інструменти, що дають числа та графіки для розділу «Навантажувальне тестування» звіту.
Усі скрипти — Python з venv проєкту (`.venv`), працюють через API (`/api`, див. `docs/API.md`),
пишуть результати в `report/data/` (CSV + JSON, стабільні імена, перезаписуються),
а `plot.py` будує `report/figures/bench_*.png`.

## Швидкий старт

```bash
# стек запущено (backend на :8000, mongos :27017, ES :9200, Redis :6379)
scripts/bench/run_all.sh --quick        # ~12 хв: перевірити, що все працює
scripts/bench/run_all.sh                # ~60 хв: повний прогін для звіту
scripts/bench/run_all.sh --no-failover  # без зупинки контейнерів
scripts/bench/run_all.sh --only "read plot"
.venv/bin/python scripts/bench/plot.py  # перебудувати графіки з наявних даних
```

Кожен скрипт має `--help`, `--base` (URL API), `--quick`, `--out-dir`, `--prefix`.

## Що вимірює кожен скрипт

| Скрипт | Що вимірює | Тривалість (повна / `--quick`) | Вихідні файли |
|---|---|---|---|
| `shard_compare.py` | ті самі N документів (1000, 5000, 20000 × 3 повтори) пишуться в нешардовану колекцію (1 шард) і в шардовану (3 шарди) через `POST /analytics/shard-write-bench` | 3–6 хв / 1 хв | `shard_compare.csv` (mean/stdev docs/s, speedup, розподіл по шардах), `shard_compare_runs.csv`, `.json` |
| `write_sweep.py` | генератор на 10, 50, 100, 250, 500, 1000, 2000, 3000, 5000 зап/с по 20 с; щосекунди `/metrics/live`: ціль vs факт загалом і по Mongo/ES/Neo4j, batch_ms, outbox. Точка насичення = факт < 90 % цілі | 4 хв / 1 хв | `write_sweep.csv`, `write_sweep_samples.csv`, `write_sweep.json` |
| `write_sweep.py --duration-test 600 --speed 2000` | 10 хв сталого запису (зразок кожні 5 с) → чи падає швидкість і коли; пауза 60 с; перезапуск на 120 с → чи знову швидко | 14 хв / 1.5 хв | `write_longrun.csv`, `write_longrun.json` |
| `loadtest_read.py` | ступінчасте **open-loop** навантаження 10, 25, 50, 100, 200, 400, 800 RPS по 20 с; суміш: пошук 50 % (2-слівні українські запити, 20 % повторів), картка епізоду 20 %, каталог з фільтрами 15 %, граф 15 %. По кожному кроку: досягнутий RPS, p50/p95/p99/max, помилки — загалом, по типах і по джерелу пошуку (redis/elastic). «Коліно» = перший крок з p95 > 100 мс або помилками > 1 % | 2–3 хв на режим / 30 с | `loadtest_read_<tag>.csv`, `.json` |
| `redis_vs_es.py` | (1) той самий пошук: перший запит (MISS → ES) vs 50 повторів (HIT → Redis); (2) напряму в обхід API, 500 ітерацій: Redis GET закешованого ключа, ES `_search`, Mongo `find_one` за id; (3) пропускна здатність кожного шляху при 32 паралельних клієнтах — практична vs теоретична; (4) 30 с запису при 500/с, той самий запит щосекунди — HIT…MISS…HIT і зростання total | 2 хв / 1 хв | `redis_vs_es.csv`, `redis_vs_es_throughput.csv`, `cache_refresh_500.csv`, `redis_vs_es.json` |
| `failover_test.py` | під записом 500/с і читанням (тіньовий читач 20 rps + власний зонд 5 rps) зупиняє `bdis_mongo_node_b` на 30 с і повертає; щосекунди: статус генератора, PRIMARY кожного RS, write rps, read p95, outbox. Перевірка: приріст Mongo == записано генератором, ES == Mongo, Neo4j == Mongo → PASS/FAIL | 2–4 хв на сценарій / 1 хв | `failover_<сценарій>.csv` (таймлайн), `failover_<сценарій>_probes.csv`, `.json` (підсумок і вердикт) |
| `plot.py` | усі графіки; пропускає ті, для яких немає даних | секунди | `report/figures/bench_*.png` |

Режими `loadtest_read.py` (і відповідні `tag` у назві файлу):

| Команда | tag |
|---|---|
| `--mode read` | `read` (змішаний кеш, 20 % повторів) |
| `--mode read --cache cold` | `read_cold` (лише унікальні запити → кожен пошук іде в ES) |
| `--mode read --cache warm` | `read_warm` (лише 50 прогрітих запитів → Redis) |
| `--mode read-during-write --write-speed 500` | `read-during-write-500` |
| `--mode read-during-write --write-speed 2000` | `read-during-write-2000` |

Сценарії `failover_test.py`:

| Команда | сценарій | що відбувається |
|---|---|---|
| (без параметрів) | `mongo_b` | `docker stop bdis_mongo_node_b` (м'яко, 10 с на завершення) |
| `--hard` | `mongo_b_hard` | `docker kill` — імітація падіння сервера |
| `--two --hard` | `mongo_bc_hard` | вбито два сервери (b, c): RS, що мали 2 члени на цих серверах, втрачають більшість → запис у них зупиняється до повернення; дані не повинні втратитись |
| `--component elastic` / `neo4j` | `elastic` / `neo4j` | зупинка ES / Neo4j: пошук іде у fallback, outbox росте й після повернення дренується (`--auto-resync`, якщо черга переповнилась) |
| `--component redis` | `redis` | зупинка Redis: пошук без кешу (source=elastic), жодних 5xx |

Скрипт **завжди повертає контейнер**, навіть якщо його перервано (Ctrl-C / помилка), крім `--leave-down`.
Docker викликається як `sg docker -c "docker ..."` (у сесії користувача немає групи docker);
якщо процес уже в групі docker — напряму.

## Графіки (`report/figures/`)

| Файл | Що показує |
|---|---|
| `bench_read_latency.png` | p50/p95/p99 vs поданий RPS для кожного режиму, лінія SLO 100 мс, «коліно» |
| `bench_read_rps.png` | досягнутий vs поданий RPS (відхилення від діагоналі = насичення) |
| `bench_read_kinds.png` | p95 за типом запиту (пошук HIT/MISS, картка, каталог, граф) |
| `bench_write_sweep.png` | ціль vs факт запису по Mongo/ES/Neo4j; час батчу |
| `bench_write_longrun.png` | швидкість запису в часі, пауза, перезапуск; outbox |
| `bench_shard_compare.png` | 1 шард vs 3 шарди, ± ст. відхилення, прискорення |
| `bench_redis_vs_es.png` | латентність одного запиту (лог. шкала): Redis / ES / Mongo, напряму й через API |
| `bench_search_max.png` | теоретична vs практична максимальна швидкість пошуку |
| `bench_cache_refresh.png` | той самий запит щосекунди під час запису: джерело (HIT/MISS), total, епоха кешу |
| `bench_failover_<сценарій>.png` | таймлайн відмови: запис по БД, латентність/помилки читання, PRIMARY кожного RS (або outbox) |
| `bench_funnel.png` | «воронка» пропускної здатності: генератор → запис у шардований Mongo → ES без кешу → API → Redis. Значення, яких немає у вимірах, позначені як **оцінка** (бліді, заштриховані) і перелічені в консолі |

Кольори: MongoDB — зелений, Elasticsearch — жовто-помаранчевий, Neo4j — синій, Redis — червоний
(плюс різні маркери/типи ліній, бо червоний і зелений погано розрізняються при дальтонізмі).

## Як читати результати

* **Латентність рахується від запланованого моменту відправки** (open-loop, без coordinated omission):
  якщо система не встигає, черга росте і це видно в p95/p99, а не «ховається» зменшенням навантаження.
  `client_lag_p95` у CSV — наскільки сам клієнт запізнювався з відправкою; якщо він > кількох мс,
  вузьке місце — генератор навантаження, а не система.
* `service_p95` — латентність від фактичної відправки; `server_p95` — із заголовка `X-Response-Time`
  (час усередині бекенду, без мережі й черги uvicorn).
* `achieved_rps` = успішні відповіді / реальний час кроку (від першого запланованого запиту до останньої
  відповіді). Якщо `achieved < offered` — система насичена.
* Вимога курсової: **p95 < 100 мс при ≥ 10 RPS** → поле `slo_10rps_ok` та `max_rps_within_slo` у JSON.
* `write_sweep`: `actual_rps` = Δ`total_written`/Δt (точніше за усереднення бекенду, `actual_rps_api`).
  Якщо Neo4j/ES повільніші за Mongo — це видно як ріст `outbox_*`, а не як падіння швидкості генератора.
* `write_longrun.json`: `run1_change_pct` — зміна швидкості між першим і останнім вікном (60 с);
  `degradation_starts_at_s` — момент, коли ковзне середнє вперше < 90 % початкового;
  `run2_vs_run1_first_pct` / `run2_vs_run1_last_pct` — чи повернулась швидкість після паузи.
  Типові причини падіння: ріст індексів (B-tree у WiredTiger перестає влазити в кеш), checkpoint-и
  WiredTiger (кожні 60 с), сегменти/merge в ES, ріст графа Neo4j, переповнення outbox,
  балансування чанків, спільний диск ноутбука.
* `failover_*.json`: `verdict` (PASS — лічильники всіх БД збігаються і нічого не втрачено;
  PASS_DELTA — приріст однаковий, але абсолютні лічильники розходилися ще до тесту; FAIL),
  `failover.<RS>.failover_s` — час до нового PRIMARY, `write_pause_longest_s` — найдовша пауза запису,
  `read_errors_during_outage`, `catch_up_s` — від `docker start` до стану «усі члени здорові, lag ≤ 2 с».

## Застереження

* **Один ноутбук.** Усі контейнери (4 «сервери» MongoDB, ES, Neo4j, Redis, backend) і сам генератор
  навантаження ділять CPU, RAM і диск. Абсолютні числа нижчі, ніж були б на реальному кластері, а
  «шардінг» не додає фізичних дисків — прискорення від 3 шард обмежене тим самим SSD.
* **Open-loop vs closed-loop.** `loadtest_read.py` — open-loop (фіксований темп, як реальні користувачі).
  Пропускна здатність у `redis_vs_es.py --parts throughput` — closed-loop (N клієнтів чекають
  відповіді перед наступним запитом) — це максимум, а не поведінка під SLO.
* Python-клієнт (aiohttp + uvloop) тримає ~4000 запитів/с; для кроків > ~1500 RPS слід стежити за
  `client_lag_p95`.
* Тести створюють дані (генератор пише; кількість документів росте між прогонами) — порівнюйте
  прогони за однакового розміру БД або очищайте `write_sweep.py --reset` (видаляє ВСІ дані!).
* `cache=cold` використовує випадковий seed, тож запити між прогонами не повторюються; але кеш живе
  60 с (TTL) — між cold/warm прогонами краще почекати ≥ 60 с або покладатися на bump епохи.
* Під час `failover --two` RS, що втратили більшість, стають read-only; генератор має чекати
  (`paused_reason`), а не губити записи — саме це перевіряє вердикт.

## Розробка без живого стеку

`dev_mock.py` — **фейковий** API з вигаданими числами (лише для перевірки скриптів і графіків).
Результати з нього НІКОЛИ не йдуть у звіт: вони пишуться з префіксом `mock_` у `report/data/mock/`.

```bash
.venv/bin/python scripts/bench/dev_mock.py &     # 127.0.0.1:8200
OUT_DIR=report/data/mock PREFIX=mock_ BASE=http://localhost:8200/api \
  FAILOVER_EXTRA="--no-docker --fault-hook /__mock/fault --count-source api" \
  scripts/bench/run_all.sh --quick
```
