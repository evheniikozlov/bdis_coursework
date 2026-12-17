"""Зміст звіту, частина C: відхилені рішення, висновки, команда, джерела, додатки."""
from __future__ import annotations

import re
from pathlib import Path

from engine import APPENDIX, BUL, CODE, H1, H2, P, TAB

ROOT = Path(__file__).resolve().parents[2]


def snippet(rel: str, start: str, end: str | None = None, max_lines: int = 60) -> str:
    """Фрагмент реального файлу: від рядка, що містить `start`, до рядка з `end` (включно)."""
    lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
    i = next(k for k, l in enumerate(lines) if start in l)
    out = []
    for l in lines[i:]:
        out.append(l)
        if (end and end in l and len(out) > 1) or len(out) >= max_lines:
            break
    return "\n".join(out)


def chapter6(N) -> list:
    rows = [
        ["Україномовний корпус і поле language", "Генератор переписано на англомовний корпус з пулу реальних статей; поле мови прибрано з усього стеку", "Україномовні тексти були синтетичними й однотипними; стемер і нормалізація залишились двомовними"],
        ["Кеш Redis з TTL 300 с без інвалідації", "Інвалідація епохою (INCR раз на ≤5 с), TTL 60 с", "Під записом кеш віддавав дані 5-хвилинної давності; видалення ключів KEYS/DEL блокує Redis"],
        ["Пропуск батчу при помилці БД («skipping batch»)", "MongoDB — повтор із backoff; ES/Neo4j — outbox + reconciler", "Пропуск означав втрату даних при відмові вузла"],
        ["Одновузлові «шарди» без реплік", "3 шарди × 3 репліки на 4 серверах + 2 mongos", "Відмова будь-якого вузла робила частину даних недоступною"],
        ["Fallback-пошук `$regex` по title/description", "Текстовий індекс MongoDB `$text` (лише title, show_title)", "Regex — повний скан сотень тисяч документів, тайм-аути → 503"],
        ["Текстовий індекс MongoDB з полем description", "Лише короткі поля", "Індекс 180 МБ, запис падав з 475 до 390 док/с"],
        ["Fuzziness по всіх полях ES, підсвічування транскрипцій з fuzzy-запитом", "Fuzziness лише на коротких полях, окремий точний highlight_query, offsets у індексі", "Підсвічування коштувало ~150 мс на запит, під записом пошук деградував до секунд"],
        ["Точний count каталогу в MongoDB", "Точний `count` в Elasticsearch (filter-контекст), MongoDB віддає лише сторінку", "На шардованій за хешем колекції count проходить SHARDING_FILTER → FETCH: читає цілий документ (~16 КБ) на кожен збіг; ліміт 1000 = до 3000 документів з диска, до 1 с під записом"],
        ["Складені індекси {topics, published}, {year, published}", "ESR-індекси з duration_sec у кінці (міграція 0004)", "Діапазон тривалості перевірявся після читання документа: «тема + тривалість + рік» до 3,9 с на 1,5 млн документів; після — десятки мс"],
        ["10 батчів/с, синхронний translog ES, snappy", "4 батчі/с, async translog, zstd/best_compression", "QLC-диск без DRAM-кешу не встигав за fsync-ами (IO pressure до 65 %)"],
        ["Агрегати графа без кешу, потім кеш без single-flight", "Stale-while-revalidate (30 с / 5 хв) + single-flight; TransientError Neo4j → 503", "Після закінчення TTL десятки одночасних агрегацій над 1,5 млн вузлів вичерпували пам'ять транзакцій Neo4j (MemoryPoolOutOfMemoryError → 500)"],
        ["Обхід усіх зв'язків супервузлів (мережа співпраці, «той самий гість», спільні гості) і всі появи в картці людини, відсортовані за датою", "Fan-out 100–200 зв'язків на вузол, появи сторінками в порядку ланцюжка + COUNT {} зі сховища ступенів, спільні гості — перетин множин від шоу", "~800 людей × ~2,5 тис. появ: мережа глибини 2 — 2,5 с, спільні гості до 1,3 с, картка 450 КБ; після — 130 мс, 40 мс, 15 КБ"],
        ["Контейнери без політики перезапуску, JVM зі swap", "`restart: unless-stopped`, tcmalloc decommit для mongod, `memswap_limit` для ES і Neo4j", "На 2,2 млн документів ядро вбило вузол MongoDB (OOM), а купа ES у swap робила пошук секундним"],
        ["Агрегації і map-reduce MongoDB без кешу", "Той самий stale-while-revalidate + single-flight, що й для графа", "На 2 млн документів під записом відкриття вкладки «Аналітика» займало до 39 с і насичувало диск — паралельні пошуки падали з MaxTimeMSExpired; з кешем повторне відкриття — 0,01 с"],
        ["`$text`-fallback із textScore і точним count", "Потоковий `$text` без textScore і count: page_size + 1, total «N+»", "На 2 млн документів textScore (етап TEXT_OR) і count проходили всі збіги — 0,8–4,6 с, тайм-аут і 503 під час відмови ES (110 помилок з 360); після — 4–6 мс, 0 помилок з 311"],
        ["Підсвічування результатів тим самим нечітким запитом", "Окремий точний `highlight_query` для всіх полів", "На 1,5 млн документів підсвічування fuzzy-термів займало ~90 мс із 115 мс запиту"],
        ["Тестові пошукові запити з україномовного словника", "Словник із того самого корпусу, що завантажено", "Запити нічого не знаходили і бенчмарк читання показував нереально низькі затримки — перші виміри читання довелося відкинути й повторити"],
        ["`uvicorn --reload` у контейнері бекенду", "Запуск без reload, `docker compose restart backend` після змін", "Збереження будь-якого файлу перезапускало бекенд разом із генератором посеред навантажувального тесту"],
        ["Ключ шардінгу за датою публікації", "Хешований show_id", "Монотонний ключ створює «гарячу» останню шарду"],
        ["Готовий ODM (Beanie/ODMantic)", "Власний легкий ODM (Data Mapper)", "Потрібен контроль ключа шардінгу у фільтрах і лінивих міграцій схеми"],
        ["Kafka між генератором і БД", "Внутрішній outbox у Redis", "Для одного продюсера і стенду на ноутбуці Kafka додала б складності й пам'яті без вимірюваної вигоди"],
        ["Повтор усього батчу, поки MongoDB не прийме його цілком", "Маршрутизація по шардах і черга для кожної шарди", "mongos чекає недоступну шарду, тож одна шарда без PRIMARY зупиняла запис у всі три (пауза 38 с при втраті двох серверів)"],
        ["Обмежений підрахунок збігів пошуку (track_total_hits 10 000)", "Точний total", "Фасети й так проходять усі збіги, тож обмеження не економило часу (67 проти 40 мс), але фільтри «до 40 хв» і «40–50 хв» показували однакові «10 000+»"],
    ]
    return [
        H1("6 Аналіз відхилених рішень"),
        P("Під час розробки частину рішень було спробувано й відкинуто за результатами вимірювань "
          "(таблиця {tab:rejected})."),
        TAB("rejected", "Відхилені рішення", ["Спробоване рішення", "На що замінено", "Причина"],
            rows, [4.6, 5.8, 6.6], font_pt=11),
    ]


def conclusions(N) -> list:
    return [
        H1("Висновки", numbered=False),
        P("У курсовій роботі спроєктовано, реалізовано й експериментально досліджено розподілену "
          "високонавантажену систему збору, збереження, повнотекстового пошуку та моніторингу інформації "
          "для предметної області «Подкасти та Гості»."),
        BUL([
            "Обґрунтовано поліглотне сховище з чотирьох БД, кожна з яких обслуговує свій клас запитів: "
            "MongoDB — документи і фільтрація, Elasticsearch — повнотекстовий пошук, Neo4j — зв'язки та "
            "рекомендації, Redis — кеш і службові структури.",
            "Застосунок побудовано за Layered + Hexagonal Architecture з CQRS на повністю асинхронному стеку; "
            "порти й заглушки дозволили тестувати бізнес-логіку без БД і розробляти UI паралельно.",
            f"Налаштовано шардінг MongoDB на 3 шарди за хешованим ключем і реплікацію 3 × 3 на 4 серверах: "
            f"відмова будь-якого сервера під навантаженням 500 док/с минає без втрат (новий PRIMARY за "
            f"{N['fo_b_failover']}–{N['fo_d_failover']} с, 0 помилок читання). Навіть повна недоступність шарди "
            f"не зупиняє запис у дві інші: її документи чекають у черзі й дописуються після повернення "
            f"(до {N['sq_queue_max']} документів за {N['sq_drain_s']} с, без втрат), а при переповненні черги "
            f"адміністратор отримує сповіщення і обирає: очистити, вивантажити на диск чи перерозподілити.",
            "Генератор отримує зворотний тиск від сховища (AIMD за часом запису батчу та пауза при переповненій "
            "черзі); повтори — лише ідемпотентні, з експоненційною затримкою і jitter; circuit breaker на кожну "
            "БД і шарду; graceful shutdown за 5,8 с зберігає offset і дописує батч.",
            f"Запис одночасно в три БД встигає за генератором до {N['write_stable_max']} док/с (пік "
            f"{N['write_peak']} док/с), робочий режим {N['write_stable']} док/с витримується разом із читанням і "
            f"тривало не деградує; читання з p95 ≤ 100 мс витримує до {N['read_max_slo']} RPS; відповідь із "
            f"кешу Redis — {N['redis_p50']} мс проти {N['es_p50']} мс в Elasticsearch.",
            "Кеш із нормалізацією (регістр, пунктуація, стоп-слова, стемінг, сортування слів) та "
            "інвалідацією епохою дає актуальність даних не гіршу за 5 с під постійним записом.",
            "Вузькі місця визначено вимірюваннями: для запису — дисковий ввід-вивід (усі шарди і репліки на "
            "одному QLC-диску), для читання — один процес бекенду, для пошуку — підсвічування нечітких термів, "
            "для графа — агрегати по всіх вузлах і супервузли. Їх послаблено стисненням і батчуванням, точним запитом "
            "підсвічування, перебудовою Cypher-запитів, обмеженням fan-out і кешем stale-while-revalidate; профілювання на 0,4, "
            "1,5 і 2,2 млн документів показало, що вузьке місце зміщується з ростом даних.",
        ]),
        P("**Чого навчилась команда:** проєктувати сховище від запитів, а не від сутностей; налаштовувати "
          "й перевіряти на практиці шардінг, набори реплік і вибори; міркувати в термінах CAP/PACELC; "
          "будувати узгодженість між сховищами через outbox замість розподілених транзакцій; вимірювати "
          "систему (процентилі, IO pressure, профілювання запитів) і приймати рішення за даними."),
        P("**Перспективи:** винесення завантажувача в окремий сервіс із брокером повідомлень (Kafka), "
          "реплікація Elasticsearch і Neo4j, розгортання шард на окремих машинах (очікуване лінійне "
          "масштабування запису), складений ключ шардінгу з вищою кардинальністю, Redis Cluster. Отримані "
          "навички безпосередньо застосовні в бекенд-розробці високонавантажених сервісів, data engineering "
          "і SRE."),
    ]


def team() -> list:
    rows = [
        ["Козлов Є. О.", "MongoDB: шардований і реплікований кластер, топологія 4 сервери × 3 RS, ініціалізація, failover-сценарії, map-reduce; керування командою (Notion, тижневі міти)"],
        ["Васильєв М. О.", "Neo4j: модель графа, пакетне оновлення UNWIND/MERGE, рекомендації, шляхи, граф співпраці"],
        ["Гарбарчук Н. О.", "Elasticsearch: маппінг, аналізатор, пошук із підсвічуванням і фасетами, оптимізація запиту"],
        ["Зубрій Б. І.", "Redis: кеш із нормалізацією та епохами, статистика, outbox; веб-інтерфейс і графіки реального часу"],
        ["Спільно", "генератор даних, архітектура (порти, CQRS), тести, бенчмарки, звіт"],
    ]
    return [
        H1("Розподіл роботи в команді", numbered=False),
        P("Комунікація: задачі — у Notion, щоденна — у Telegram, щотижневі зустрічі — у Discord. "
          "Кожен учасник працював у власній гілці git (`mongodb`, `neo4j`, `elasticsearch`, `redis`), "
          "спільний код — у `main`."),
        TAB("team", "Внесок учасників", ["Учасник", "Зона відповідальності"], rows, [4.0, 13.0]),
    ]


REFS = [
    "ДСТУ 3008:2015. Інформація та документація. Звіти у сфері науки і техніки. Структура та правила оформлювання. [Чинний від 2017-07-01]. Вид. офіц. Київ : ДП «УкрНДНЦ», 2016. 26 с.",
    "ДСТУ 8302:2015. Інформація та документація. Бібліографічне посилання. Загальні положення та правила складання. [Чинний від 2016-07-01]. Вид. офіц. Київ : ДП «УкрНДНЦ», 2016. 16 с.",
    "Kleppmann M. Designing Data-Intensive Applications. Sebastopol : O'Reilly Media, 2017. 616 p.",
    "Brewer E. A. Towards robust distributed systems. Proceedings of the 19th Annual ACM Symposium on Principles of Distributed Computing (PODC). Portland, 2000. P. 7.",
    "Gilbert S., Lynch N. Brewer's conjecture and the feasibility of consistent, available, partition-tolerant web services. ACM SIGACT News. 2002. Vol. 33, No. 2. P. 51–59.",
    "Abadi D. Consistency Tradeoffs in Modern Distributed Database System Design: CAP is Only Part of the Story. Computer. 2012. Vol. 45, No. 2. P. 37–42.",
    "Cockburn A. Hexagonal architecture. 2005. URL: https://alistair.cockburn.us/hexagonal-architecture/ (дата звернення: 10.12.2026).",
    "Fowler M. CQRS. 2011. URL: https://martinfowler.com/bliki/CQRS.html (дата звернення: 10.12.2026).",
    "Richardson C. Microservices Patterns. Shelter Island : Manning, 2018. 520 p. (Pattern: Transactional outbox).",
    "MongoDB Manual: Sharding. URL: https://www.mongodb.com/docs/manual/sharding/ (дата звернення: 12.12.2026).",
    "MongoDB Manual: Replication. URL: https://www.mongodb.com/docs/manual/replication/ (дата звернення: 12.12.2026).",
    "MongoDB Manual: Write Concern. URL: https://www.mongodb.com/docs/manual/reference/write-concern/ (дата звернення: 12.12.2026).",
    "Elasticsearch Guide [8.12]: Highlighting. URL: https://www.elastic.co/guide/en/elasticsearch/reference/8.12/highlighting.html (дата звернення: 16.12.2026).",
    "Elasticsearch Guide [8.12]: Tune for indexing speed. URL: https://www.elastic.co/guide/en/elasticsearch/reference/8.12/tune-for-indexing-speed.html (дата звернення: 16.12.2026).",
    "Neo4j Cypher Manual 5. URL: https://neo4j.com/docs/cypher-manual/5/ (дата звернення: 12.12.2026).",
    "Redis documentation: Caching. URL: https://redis.io/docs/latest/ (дата звернення: 12.12.2026).",
    "FastAPI documentation. URL: https://fastapi.tiangolo.com/ (дата звернення: 12.12.2026).",
    "Linux kernel documentation: PSI — Pressure Stall Information. URL: https://docs.kernel.org/accounting/psi.html (дата звернення: 16.12.2026).",
    "Методичні вказівки до виконання курсової роботи з дисципліни «Бази даних та інформаційні системи» / уклад. О. А. Дмитренко. Київ : КПІ ім. Ігоря Сікорського, 2026.",
]


def references() -> list:
    return [H1("Перелік джерел посилання", numbered=False), BUL(REFS, numbered=True)]


def appendices(N) -> list:
    api_rows = [
        ["POST /api/search", "пошук: Redis → ES → Mongo `$text`; source, took_ms, normalized_query, cache_key"],
        ["GET /api/search/recent", "останні запити зі статусом «Знайдено/Пусто»"],
        ["GET /api/episodes, /api/episodes/{id}", "каталог із фільтрами, картка епізоду"],
        ["POST/PUT/DELETE /api/episodes", "CRUD (команди CQRS, fan-out у ES і Neo4j)"],
        ["GET /api/people/{id}, /api/graph/*", "сторінка людини, рекомендації, шляхи, топ гостей"],
        ["POST /api/generator/start|stop|reset|speed", "керування генератором (10–5000 док/с)"],
        ["GET/POST /api/shadow", "тіньовий читач (0–200 RPS, повтори ≤ 20 %)"],
        ["GET /api/metrics/live", "запис/читання/кеш/процес, ряди за 120 с"],
        ["GET /api/cluster/topology", "сервери, члени RS, ролі, лаг, документи по шардах"],
        ["GET /api/health/deep", "пінг і затримка кожного компонента"],
        ["GET /api/analytics/mapreduce|explain, POST shard-write-bench", "map-reduce, плани, 1 vs 3 шарди"],
        ["GET /api/logs, /api/logs/stream, PUT /api/logs/level", "пошук логів, SSE, рівень у рантаймі"],
        ["POST /api/admin/resync/{db}, GET /api/admin/outbox", "перебудова ES/Neo4j з Mongo, стан outbox"],
        ["GET /api/admin/mongo-queue, POST …/limit, POST …/{shard}/{clear|disk|redistribute}", "черга запису кожної шарди, ліміт, дії адміністратора при переповненні"],
        ["POST /api/generator/backpressure", "SLO часу запису батчу для зворотного тиску"],
        ["POST /api/admin/fault/logfile", "імітація відмови файлу логів"],
    ]
    return [
        APPENDIX("А", "Лістинги ключових фрагментів коду"),
        P("Лістинг А.1 – Нормалізація пошукового запиту (backend/app/core/text.py)", indent=False),
        CODE(snippet("backend/app/core/text.py", "def normalize_query", "return \" \".join")),
        P("Лістинг А.2 – Ключ кешу з епохою (backend/app/application/cache.py)", indent=False),
        CODE(snippet("backend/app/application/cache.py", "def search_cache_key", "return f\"search:v")),
        P("Лістинг А.3 – Пошук із кешем і деградацією (backend/app/application/queries.py)", indent=False),
        CODE(snippet("backend/app/application/queries.py", "async def _search_backend", "return resp, \"mongo-fallback\"")),
        P("Лістинг А.4 – Запис у вторинну БД з outbox (backend/app/application/commands.py)", indent=False),
        CODE(snippet("backend/app/application/commands.py", "async def _write_secondary", "return \"ok\"", 45)),
        P("Лістинг А.5 – Рекомендації «випуски з тим самим гостем» (Cypher)", indent=False),
        CODE(snippet("backend/app/services/neo4j_service.py", "RECOMMEND_BY_GUEST = \"\"\"", "LIMIT $limit")),
        P("Лістинг А.6 – Опис топології наборів реплік (docker/mongo/init-cluster.js)", indent=False),
        CODE(snippet("docker/mongo/init-cluster.js", "const REPLICA_SETS", "];", 45)),
        APPENDIX("Б", "Програмний інтерфейс (API)"),
        TAB("api", "Основні ендпоінти бекенду (повний опис — docs/API.md)", ["Ендпоінт", "Призначення"],
            api_rows, [7.0, 10.0], font_pt=11),
        APPENDIX("В", "Інструкція запуску та демонстрації"),
        CODE("""make up                       # зібрати й запустити 12 контейнерів (~1.5 хв до healthy)
make ps                       # стан і healthcheck
open http://localhost:3000    # UI
make test                     # тести на заглушках
make test-real                # тести на живому кластері
make topology                 # PRIMARY/SECONDARY кожного набору реплік
scripts/demo/kill_server.sh b [--hard]   # вимкнути «сервер» MongoDB
scripts/demo/restore_server.sh b         # повернути
scripts/demo/shard.sh stop 3             # шарда недоступна цілком (усі 3 репліки)
scripts/demo/shard.sh start 3            # повернути; черга шарди дописується
docker stop bdis_backend                 # graceful shutdown (≤ 6 с, offset збережено)
scripts/bench/run_all.sh                 # усі бенчмарки (~60 хв) → report/data, report/figures
.venv/bin/python scripts/migrate.py schema status --db podcasts"""),
    ]
