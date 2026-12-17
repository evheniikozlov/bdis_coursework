# Архітектура системи BDIS Podcasts

## Загальна схема

```
                          ┌─────────────────────────┐
                          │     Frontend (nginx)     │
                          │   HTML + CSS + JS        │
                          │      :3000               │
                          └────────┬────────────────┘
                                   │ /api/*
                          ┌────────▼────────────────┐
                          │   Backend (FastAPI)      │
                          │   Python, async          │
                          │      :8000               │
                          └──┬──────┬──────┬──────┬─┘
                             │      │      │      │
              ┌──────────────▼┐  ┌──▼───┐ ┌▼────┐ ┌▼─────┐
              │   MongoDB     │  │ ES   │ │Neo4j│ │Redis │
              │  (sharded)    │  │      │ │     │ │      │
              │  3 shards     │  │:9200 │ │:7687│ │:6379 │
              │  :27017       │  │      │ │     │ │      │
              └───────────────┘  └──────┘ └─────┘ └──────┘
```

---

## Структура проєкту

```
bdis_coursework/
├── backend/                          # FastAPI (Python 3.12, asyncio)
│   ├── Dockerfile · logging.yaml · pytest.ini
│   ├── app/
│   │   ├── main.py                   # застосунок, middleware метрик, обробка помилок (503), lifespan
│   │   ├── config.py                 # Pydantic Settings (.env)
│   │   ├── dependencies.py           # композиційний корінь: сервіси, фонові задачі, graceful shutdown
│   │   ├── application/              # шар застосунку (CQRS)
│   │   │   ├── commands.py           # запис: MongoDB → ES ‖ Neo4j (outbox), інвалідація кешу
│   │   │   ├── queries.py            # читання: кеш Redis, fallback-и, SWR-кеш агрегатів, health
│   │   │   ├── cache.py · ports.py   # ключі кешу, порти (інтерфейси)
│   │   ├── core/
│   │   │   ├── errors.py             # класифікація збоїв БД, CircuitBreaker
│   │   │   ├── shard_map.py          # хеш show_id як у MongoDB + чанки → шарда
│   │   │   ├── metrics.py            # 1-секундні кошики: RPS, перцентилі, запис по БД і шардах
│   │   │   ├── resilient_file.py     # файл логів, що переживає видалення/відмову диска
│   │   │   ├── log_buffer.py · logging_config.py · odm.py · text.py
│   │   ├── loader/                   # запис даних
│   │   │   ├── data_loader.py        # генератор: JSONL → MongoDB → ES ‖ Neo4j, offset, ретраї
│   │   │   ├── speed_controller.py   # швидкість (token bucket) + backpressure (AIMD)
│   │   │   ├── shard_writer.py       # черга запису по шардах, моніторинг шард, дії адміністратора
│   │   │   ├── outbox.py · reconciler.py   # відкладений запис у ES/Neo4j і дозапис
│   │   │   └── shadow_reader.py      # фонове навантаження читання
│   │   ├── migrations/               # міграції індексів MongoDB (m0001…m0004)
│   │   ├── models/                   # Pydantic-контракти API
│   │   ├── routers/                  # тонкі HTTP-ендпоінти (docs/API.md)
│   │   └── services/                 # адаптери БД: mongodb, elasticsearch, neo4j, redis, cluster, stubs
│   └── tests/                        # 225 тестів на заглушках + інтеграційні на живому кластері
├── frontend/                         # vanilla JS SPA (nginx, проксі /api → backend)
│   ├── index.html · css/style.css · nginx.conf
│   └── js/  api.js · app.js · charts.js · util.js · tabs/{overview,cluster,search,catalog,graph,analytics,logs}.js
├── data_generation/                  # генератор синтетичного корпусу (GENERATE_CORPUS.md)
├── docker/mongo/                     # entrypoint-и серверів і mongos, ініціалізація кластера, healthcheck
├── scripts/
│   ├── demo/                         # shard.sh, kill_server.sh, restore_server.sh, status.sh, failover_check.sh
│   ├── bench/                        # навантажувальні тести та графіки
│   ├── migrate.py · init_mongo_sharding.sh
├── docs/                             # ARCHITECTURE, API, MIGRATIONS
├── report/                           # пояснювальна записка: build/ (python-docx), data/, figures/, docx/pdf
├── docker-compose.yml                # 12 контейнерів: 4 сервери MongoDB, 2 mongos, ES, Neo4j, Redis, backend, frontend, init
├── Makefile · requirements.txt · .env.example
└── PROJECT_INFO.md                   # опис системи, рішення та виміри
```

---

## Відмовостійкість запису

### Черга запису по шардах (`loader/shard_writer.py`)

mongos приймає батч цілком: якщо одна шарда недоступна, `insert_many` чекає на неї, а повтор батчу
зупиняв би й дві живі шарди. Тому бекенд маршрутизує сам:

1. **Карта шард.** `core/shard_map.py` рахує той самий хеш, що й MongoDB для ключа `{show_id: hashed}`
   (md5 від BSON-елемента, перші 8 байт; звірено з `$toHashedIndexKey`), і знаходить чанк у
   `config.chunks` (оновлення кожні 30 с; копія в Redis на випадок старту без MongoDB).
2. **Стан шард.** На кожен replica set — окремий клієнт драйвера з heartbeat 1 с: є PRIMARY → `up`,
   лише SECONDARY → `readonly`, ніхто не відповідає → `down` (реакція 1–2 с, без запитів у event loop).
3. **Запис.** Батч генератора розкладається по шардах; групи живих шард пишуться паралельно з
   таймаутом операції 5 с (CSOT, `timeoutMS`), група недоступної шарди — одразу в її чергу.
   Circuit breaker на кожну шарду не дає повторно чекати таймаутів.
4. **Черга.** Redis list `mongoq:{shard}` (переживає рестарт бекенду); якщо Redis теж недоступний —
   обмежена черга в пам'яті, яка при graceful shutdown вивантажується на диск (`spool/`).
5. **Дозапис.** Коли шарда знову `up`, фонова задача дозаписує чергу порціями по 500 (FIFO: поки черга
   не порожня, нові документи шарди теж ідуть у хвіст) і тільки після цього індексує їх у ES/Neo4j.
6. **Переповнення.** Черга ≥ ліміту (20 000, змінюється в UI) → ERROR «сповіщення адміністратору», банер
   у UI, генератор на паузі (backpressure). Дії: **очистити чергу** (свідома втрата), **вивантажити на
   диск** (spool-файл, далі пишемо туди), **перерозподілити між іншими шардами** (бази
   `podcasts_spill_<shard>` з PRIMARY-шардою = жива шарда; документи одразу доступні для пошуку, після
   повернення шарди переносяться на неї).
7. **Читання без шарди.** Каталог, агрегації й fallback-пошук додають фільтр `show_id ∈ шоу живих шард`:
   mongos шле запит лише на живі шарди, відповідь миттєва з позначкою `partial` (без фільтра запит чекав
   би мертву шарду до таймауту). Повнотекстовий пошук (ES) бачить усі документи.

Виміряно (300 док/с, `scripts/demo/shard.sh stop 3`): shard1 ≈ 105 і shard2 ≈ 90 док/с до, під час і після
відключення; черга shard3 росла на ~105 док/с; після повернення 4 тис. документів дозаписано за ~10 с;
Mongo = ES = Neo4j після кожного сценарію.

### Backpressure (`loader/speed_controller.py`)

Генератор отримує відгук від запису: медіану часу циклу батчу (MongoDB + очікування ES/Neo4j попереднього
батчу) за останні 8 батчів. Більше за SLO (600 мс, змінюється в UI) — дозволена швидкість × 0,7 (не частіше
разу на секунду), менше — +5 % цільової за секунду (AIMD, як у TCP). Розмір батчу йде за дозволеною
швидкістю. Друге джерело тиску — переповнена черга шарди (пауза до рішення адміністратора).

### Ретраї, circuit breaker, graceful shutdown

- **Ретраї** лише ідемпотентних операцій (унікальний індекс `{show_id, episode_id}`, `_id` в ES, `MERGE` у
  Neo4j); експоненційна затримка 0,25 → 5 с з jitter (`delay/2 + U(0, delay/2)`), щоб клієнти не били в
  кластер синхронно; загальний бюджет 60 с; драйвер додатково робить `retryWrites` (1 повтор).
- **Circuit breaker** (`core/errors.py`): після збою компонент вважається недоступним 1–10 с (експоненційно),
  потім один пробний виклик (half-open). Є на Redis, пошук ES, запис у ES/Neo4j, кожну шарду MongoDB.
- **Graceful shutdown**: `docker stop` → SIGTERM → uvicorn не приймає нові запити й за ≤ 5 с закриває
  з'єднання (`--timeout-graceful-shutdown 5`, інакше SSE логів тримав би процес до SIGKILL) → lifespan:
  тіньовий читач, генератор (дописує батч, зберігає offset), черги шард (пам'ять → диск), reconciler,
  закриття клієнтів БД. Виміряно: 5,8 с.
- **Файли**: лог-файл перевідкривається після видалення; відмова диска → записи у файл пропускаються,
  stdout і буфер UI працюють, повтор кожні 5 с, стан у `/api/health/deep` (fault injection:
  `POST /api/admin/fault/logfile`). Відмова spool-файлу → черга лишається в Redis/пам'яті.

---

## Ключові архітектурні рішення

### 1. Abstract Base Classes (ABC) — `services/base.py`

Центральний файл проєкту. Визначає 4 інтерфейси:

| Клас | Методів | Хто реалізує | Драйвер |
|------|---------|-------------|---------|
| `MongoServiceBase` | 12 | Женя | `motor` (async) |
| `ElasticServiceBase` | 7 | Назар | `elasticsearch[async]` |
| `Neo4jServiceBase` | 10 | Міша | `neo4j` (async) |
| `RedisServiceBase` | 10 | Женя | `redis[hiredis]` (async) |

**Роутери залежать ТІЛЬКИ від ABC** — ніколи від конкретних реалізацій. Це дозволяє підміняти реальні сервіси на стаби через DI.

### 2. Dependency Injection — `dependencies.py`

```python
# Перемикач в одному місці:
if settings.use_stubs:
    service = MongoServiceStub()     # in-memory, без Docker
else:
    service = MongoService()         # реальна MongoDB через motor

# Роутери отримують сервіс через Depends():
@router.get("/episodes")
async def list_episodes(mongo: MongoServiceBase = Depends(get_mongo_service)):
    return await mongo.list_episodes(...)
```

Кожен сервіс — глобальний синглтон. Створюється один раз при першому запиті, живе до shutdown.

### 3. Стаби — `services/stubs.py`

In-memory реалізації всіх 4 сервісів (~430 рядків). Дозволяють:
- Запустити повністю робочий API **без Docker** (`USE_STUBS=true`)
- Фронтенд-розробнику працювати без залежності від бекенд-команди
- Запускати інтеграційні тести API без зовнішніх сервісів

### 4. Lifespan — `main.py`

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: налаштування логування
    yield
    # Shutdown: закрити всі з'єднання до БД
    await shutdown_services()
```

Сервіси підключаються ліниво (при першому запиті), але вимикаються всі разом при shutdown.

---

## Шари додатку

```
┌─────────────┐
│   Routers   │  ← HTTP endpoints, валідація query params
│  (тонкі)    │  ← Не містять бізнес-логіки
├─────────────┤
│  Services   │  ← Бізнес-логіка, взаємодія з БД
│  (ABC)      │  ← Кожен сервіс = один драйвер до однієї БД
├─────────────┤
│   Models    │  ← Pydantic моделі (request/response контракти)
│  (shared)   │  ← Спільні для всіх шарів
├─────────────┤
│   Loader    │  ← Фоновий процес завантаження даних
│  (async)    │  ← Fan-out: JSONL → MongoDB + ES + Neo4j
└─────────────┘
```

### Роутери (тонкий шар)

Роутер отримує HTTP запит, дістає потрібні сервіси через `Depends()`, викликає метод сервісу, повертає результат. **Роутери не містять бізнес-логіки** — тільки оркестрацію.

Приклад — пошук з кешуванням (`routers/search.py`):
```python
@router.post("", response_model=SearchResponse)
async def search(request: SearchRequest, redis: ..., elastic: ...):
    cached = await redis.get_cached(request.query)  # 1. Перевірити кеш
    if cached is not None:
        return SearchResponse(**cached)

    result = await elastic.search(request)            # 2. Пошук в ES
    await redis.set_cached(request.query, result.model_dump())  # 3. Зберегти в кеш
    return result
```

Приклад — створення епізоду (fan-out у 3 БД) (`routers/episodes.py`):
```python
@router.post("/episodes", status_code=201)
async def create_episode(episode: EpisodeCreate, mongo: ..., elastic: ..., neo4j: ...):
    result = await mongo.create_episode(episode)       # 1. MongoDB (source of truth)
    data = episode.model_dump()
    await elastic.index_episode(data)                  # 2. Elasticsearch (search index)
    await neo4j.upsert_episode_graph(data)             # 3. Neo4j (graph)
    return result
```

### Моделі (Pydantic)

Ієрархія моделей епізоду:

```
EpisodeCreate          ← Мінімальний набір полів (12 обов'язкових)
    │
    ▼
Episode                ← + 15 опціональних полів збагачення (extra="allow")
    │                     transcript, chapters, sponsors, ratings,
    ▼                     тематичні поля (paper_references, github_links...)
EpisodeCard            ← Повна картка для сторінки деталей (== Episode)
EpisodeListItem        ← Компактна версія для списків (9 полів)
```

Гетерогенна схема (кожен документ має різний набір полів) — **обґрунтування MongoDB**.

---

## CQRS Flow (Command Query Responsibility Segregation)

```
WRITE (Command):
  API/Generator
    ├──→ MongoDB      (source of truth — повний документ)
    ├──→ Elasticsearch (search index — тільки текстові поля)
    └──→ Neo4j        (graph — тільки вузли та зв'язки)

READ (Query):
  Повнотекстовий пошук → Redis (cache) → Elasticsearch
  Документи/фільтрація → MongoDB
  Зв'язки/рекомендації → Neo4j
  Статистика            → Redis (counters)
```

**Write path:** Кожен запис потрапляє в 3 БД. MongoDB — єдине джерело правди. ES та Neo4j — проєкції для оптимізованих читань.

**Read path:** Кожен тип запиту йде до оптимальної БД. Повторні пошукові запити обслуговуються з Redis cache (~1ms замість ~50ms).

---

## Polyglot Persistence — обґрунтування

### MongoDB — основне сховище документів
- **Що зберігає:** Повні документи епізодів з гетерогенною схемою
- **Чому:** Документна модель ідеальна для подкастів — кожен епізод має різний набір полів (chapters, sponsors, ratings, transcript). SQL потребував би 10+ таблиць та JOIN для одного запиту. MongoDB зберігає все в одному документі → 1 запит замість N JOIN-ів
- **Шардінг:** 3 ноди, shard key = `show_id` (hashed) — рівномірний розподіл
- **Індекси:** episode_id (unique), show_id, topics, year, language, duration_sec, published

### Elasticsearch — повнотекстовий пошук
- **Що зберігає:** Текстові поля для пошуку (title, description, transcript)
- **Чому:** Пошук по транскрипціях (3000-8000 слів) через `LIKE %...%` в SQL неможливий під навантаженням. ES використовує інвертований індекс → пошук за мілісекунди. Додатково: highlighting, fuzzy search, facets
- **Mapping:** text fields з `standard` analyzer + keyword fields для faceted aggregation

### Neo4j — графові зв'язки та рекомендації
- **Що зберігає:** Вузли (Person, Show, Episode) та зв'язки (HOSTS, BELONGS_TO, APPEARED_IN)
- **Чому:** Запит "знайти всі подкасти де гість X з'являвся разом з гостем Y" в SQL потребує 4-5 JOIN-ів. В Neo4j це 3-рядковий Cypher запит. Рекомендації "схожі подкасти" працюють миттєво через обхід графа
- **Constraints:** Unique на person_id, show_id, episode_id

### Redis — кеш та стан
- **Що зберігає:** Кеш пошукових результатів, лічильники статистики, конфіг генератора
- **Чому:** Повторні запити (або з переставленими словами) не повинні навантажувати ES. Нормалізація запиту + кеш → відповідь за 1-2ms замість 50ms
- **Нормалізація:** `"Green Energy"` → `"energy green"` (lowercase, sort words) — однаковий cache key

---

## Дані — що де зберігається

### MongoDB (повний документ)

Обов'язкові поля (12):
```
episode_id, show_id, show_title, title, description, topics[],
host_ids[], guest_ids[], guest_names[], published, year,
duration_sec, language
```

Опціональні поля збагачення (змінна схема):
```
format (audio/video/live), video{}, live{}
transcript (3000-8000 слів), transcript_stats{}
chapters[{start_sec, title}], sponsors[{name, url, promo_code}]
ratings{score, count, source}, social_media{}, show_notes
location{city, venue}, season_info{season, episode}
```

Тематичне збагачення (залежить від topics):
```
ML:       github_links[]
Science:  paper_references[{doi, journal}]
Startups: funding_mentioned{company, round, amount_usd}
Cinema:   films_discussed[{title, year, director}]
History:  historical_period{era, start_year, end_year}
```

### Elasticsearch (тільки пошукові поля)

| Поле | Тип ES | Призначення |
|------|--------|------------|
| `episode_id` | keyword | Зв'язок з MongoDB |
| `title` | text (standard) | Пошук, boost ×3 |
| `description` | text (standard) | Пошук, boost ×2 |
| `transcript` | text (standard) | Пошук (основне поле) |
| `show_title` | text (standard) | Пошук по назві подкасту |
| `guest_names` | text | Пошук по імені гостя |
| `topics` | keyword[] | Faceted aggregation |
| `year` | integer | Фільтр |
| `language` | keyword | Фільтр |
| `duration_sec` | integer | Range filter |
| `published` | date | Сортування |

### Neo4j (графова структура)

Вузли:
```
(:Person  {person_id, name})
(:Show    {show_id, show_title, topics[]})
(:Episode {episode_id, title, published, duration_sec})
```

Зв'язки:
```
(Person)-[:HOSTS]->(Show)           — ведучий веде подкаст
(Episode)-[:BELONGS_TO]->(Show)     — епізод належить подкасту
(Person)-[:APPEARED_IN]->(Episode)  — гість виступив у епізоді
```

### Redis (кеш та стан)

| Ключ | Тип | TTL | Опис |
|------|-----|-----|------|
| `search:v{epoch}:{norm}\|topic\|year\|min\|max\|page\|size` | string (JSON) | 60 с | Результат пошуку; `norm` — нормалізований запит |
| `cache:epoch` | integer | — | «Покоління» кешу; `INCR` інвалідує весь пошуковий кеш (генератор — не частіше ніж раз на 5 с, CRUD — одразу) |
| `graph:top_guests:{limit}`, `graph:shows:{topic}:{limit}` | string (JSON `{t, v}`) | свіже 30 с, живе 5 хв | Агрегати Neo4j: stale-while-revalidate + single-flight |
| `agg:count_by_topic`, `agg:avg_duration`, `analytics:mapreduce:{metric}`, `analytics:explain:{kind}:{show}:{year}` | string (JSON `{t, v}`) | свіже 30 с, живе 5 хв | Агрегати MongoDB (вкладка «Аналітика»), той самий механізм |
| `recent:queries` | list | — | Останні запити для UI (статус, джерело, час) |
| `stat:total_queries`, `stat:cache_hits`, `stat:cache_misses`, `stat:total_records` | integer | — | Лічильники |
| `loader:offset`, `loader:cycle`, `loader:byte_offset` | string | — | Позиція генератора (продовження після рестарту) |
| `outbox:elastic`, `outbox:neo4j` | list | — | Відкладені записи у вторинні БД (ліміт 200 000) |
| `outbox:needs_resync` | string (JSON) | — | Outbox переповнено → потрібна повна перебудова |
| `shadow:config` | string (JSON) | — | Налаштування тіньового читача |

---

## API Endpoints

| Метод | Шлях | Роутер | БД | Опис |
|-------|------|--------|----|------|
| GET | `/api/health` | main | — | Health check |
| GET | `/api/episodes` | episodes | Mongo | Список з фільтрами + пагінація |
| POST | `/api/episodes` | episodes | Mongo+ES+Neo4j | Створити (fan-out) |
| GET | `/api/episodes/{id}` | episodes | Mongo | Картка епізоду |
| PUT | `/api/episodes/{id}` | episodes | Mongo | Оновити |
| DELETE | `/api/episodes/{id}` | episodes | Mongo | Видалити |
| GET | `/api/shows/{id}` | episodes | Mongo | Деталі подкасту |
| GET | `/api/aggregations/topics` | episodes | Mongo | Кількість по темах |
| GET | `/api/aggregations/duration` | episodes | Mongo | Середня тривалість по темах |
| POST | `/api/search` | search | Redis→ES | Пошук (cache → Elasticsearch) |
| GET | `/api/search/suggest` | search | ES | Автодоповнення |
| GET | `/api/people/{id}?offset&limit` | people | Neo4j | Профіль гостя/ведучого: `total_appearances`, `appearances_by_show`, сторінка появ (limit ≤ 500, за замовч. 100) |
| GET | `/api/recommendations/by-topic/{show_id}` | graph | Neo4j | Схожі подкасти |
| GET | `/api/recommendations/by-guest/{episode_id}` | graph | Neo4j | Епізоди з тим самим гостем |
| GET | `/api/graph/collaborations/{person_id}` | graph | Neo4j | Граф співпраць (fan-out 100 зв'язків на вузол — супервузли) |
| GET | `/api/stats` | stats | All | Статистика системи |
| GET | `/api/stats/cache` | stats | Redis | Статистика кешу |
| POST | `/api/generator/speed` | generator | Redis | Встановити швидкість |
| GET | `/api/generator/speed` | generator | Redis | Поточна швидкість |
| POST | `/api/generator/start` | generator | All | Старт завантаження |
| POST | `/api/generator/stop` | generator | — | Стоп |
| GET | `/api/generator/status` | generator | Redis | Статус генератора |

---

## MongoDB Shard Topology

```
  ┌─────────────┐
  │   mongos     │  ← router (:27017)
  │  (router)    │
  └──┬──┬──┬────┘
     │  │  │
  ┌──▼┐┌▼─┐┌▼──┐    ┌────────────┐
  │S1 ││S2││S3 │    │ ConfigSvr  │
  │   ││  ││   │    │ (replSet)  │
  └───┘└──┘└───┘    └────────────┘

Shard key: show_id (hashed)
Database: podcasts
Collection: episodes
```

**Чому `show_id` (hashed):**
- Рівномірний розподіл даних по 3 шардах (hashed key → uniform distribution)
- Епізоди одного шоу потрапляють на один шард → ефективні запити по шоу
- Не використовуємо `episode_id` — він монотонно зростає (всі нові записи на один шард)

**Ініціалізація:** `scripts/init_mongo_sharding.sh` — виконується один раз після першого `docker compose up`:
1. Ініціалізує config replica set
2. Ініціалізує 3 shard replica sets
3. Додає шарди в mongos
4. Увімкнює шардінг на базі `podcasts`
5. Шардує колекцію `episodes` по `show_id` (hashed)

---

## Docker Compose — контейнери

| Контейнер | Образ | Порти | Призначення |
|-----------|-------|-------|-------------|
| `bdis_mongo_configsvr` | mongo:7 | — (internal 27019) | Config server (replSet configRS) |
| `bdis_mongo_shard1` | mongo:7 | — (internal 27018) | Shard 1 (replSet shard1RS) |
| `bdis_mongo_shard2` | mongo:7 | — (internal 27018) | Shard 2 (replSet shard2RS) |
| `bdis_mongo_shard3` | mongo:7 | — (internal 27018) | Shard 3 (replSet shard3RS) |
| `bdis_mongos` | mongo:7 | 27017 | Router (mongos) |
| `bdis_elasticsearch` | elasticsearch:8.12.0 | 9200 | Повнотекстовий пошук |
| `bdis_neo4j` | neo4j:5 | 7474, 7687 | Графова БД |
| `bdis_redis` | redis:7 | 6379 | Кеш та стан |
| `bdis_backend` | python:3.12-slim | 8000 | FastAPI API |
| `bdis_frontend` | nginx:alpine | 3000 | Статичні файли + проксі |

Всі контейнери в одній bridge мережі `bdis_net`. Кожна БД має persistent volume.

---

## Генератор даних (Data Loader)

### Pipeline

```
data_generation/generate_corpus.py    ← Генерує JSONL файл (епізоди, шоу, люди)
        │
        ▼
data_generation/corpus.jsonl          ← Корпус (50 000 епізодів, англ.)
        │
        ▼
backend/app/loader/data_loader.py     ← Читає JSONL, батчами відправляє в 3 БД
        │
        ├──→ mongo.bulk_insert_episodes(batch)
        ├──→ elastic.bulk_index_episodes(batch)
        └──→ neo4j.bulk_upsert_graph(batch)
```

### Rate limiting

Швидкість задається слайдером (`PUT /api/generator/speed`, 10…5000 док/с) і змінюється на льоту.
Генератор робить 4 батчі на секунду: `batch = clamp(speed / 4, 1, 500)`; якщо батч записано швидше за
250 мс — чекає залишок. Запис: MongoDB (`w:majority`) → потім паралельно Elasticsearch і Neo4j
(конвеєр: наступний батч читається, поки попередній пишеться у вторинні БД).

Стійкість: MongoDB недоступна → повтор батчу з backoff (після 60 с — зупинка з ERROR, offset
збережено); ES/Neo4j недоступні → id в outbox, reconciler дописує після відновлення. Offset —
у Redis, тому рестарт не дублює і не пропускає записи. Деталі та виміри — у розділах 4–5 звіту (`report/`).

### Збагачення даних

`data_generation/enrich.py` додає змінний набір полів до кожного епізоду:
- **Формат:** 50% audio, 20% video, 30% live (з platform, viewer_peak)
- **Контент:** transcript (60%), chapters (40%), show_notes (30%)
- **Метадані:** sponsors (25%), ratings (35%), social_media (20%), location (15%)
- **Тематичні:** ML → github_links, Science → paper_references, тощо

Це створює гетерогенну схему — кожен документ має інший набір полів.

---

## Тестування

### Рівні тестів

| Рівень | Файл | БД | Запуск |
|--------|------|----|--------|
| API інтеграційні | `test_api.py` | Стаби (in-memory) | `pytest tests/test_api.py` |
| MongoDB unit | `test_mongodb.py` | Реальна MongoDB | `docker compose up -d mongos ...` |
| Redis unit | `test_redis.py` | Реальний Redis | `docker compose up -d redis` |
| Elasticsearch unit | `test_elasticsearch.py` | Реальний ES | `docker compose up -d elasticsearch` |
| Neo4j unit | `test_neo4j.py` | Реальний Neo4j | `docker compose up -d neo4j` |

### Незалежність тестів

Кожен учасник тестує свій сервіс ізольовано:
- Піднімає **тільки свою БД** в Docker
- Створює тестові дані **напряму через свій сервіс** (не через генератор)
- Не залежить від роботи інших учасників

Приклад для Назара (Elasticsearch):
```bash
docker compose up -d elasticsearch       # тільки ES
cd backend && python -m pytest tests/test_elasticsearch.py -v
```

### Стаби для інтеграційних тестів

`tests/conftest.py` встановлює `USE_STUBS=true` → всі API тести працюють без Docker. 9 тестів перевіряють повний API flow: health, CRUD, search, stats, generator.

---

## Конфігурація

### Змінні оточення (`.env.example`)

```ini
# MongoDB (sharded cluster)
MONGO_URI=mongodb://mongos:27017         # Docker: mongos, локально: localhost
MONGO_DB=podcasts

# Elasticsearch
ELASTIC_URL=http://elasticsearch:9200     # Docker: elasticsearch, локально: localhost

# Neo4j
NEO4J_URI=bolt://neo4j:7687              # Docker: neo4j, локально: localhost
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=password

# Redis
REDIS_URL=redis://redis:6379/0           # Docker: redis, локально: localhost

# Application
USE_STUBS=false                           # true = in-memory стаби (без Docker)
LOG_LEVEL=INFO
CORS_ORIGINS=http://localhost:3000

# Generator
CORPUS_PATH=data_generation/corpus.jsonl
DEFAULT_GENERATOR_SPEED=100
```

### Pydantic Settings (`config.py`)

```python
class Settings(BaseSettings):
    mongo_uri: str = "mongodb://localhost:27017"
    elastic_url: str = "http://localhost:9200"
    neo4j_uri: str = "bolt://localhost:7687"
    redis_url: str = "redis://localhost:6379/0"
    use_stubs: bool = True
    # ...
    model_config = {"env_file": ".env"}
```

Пріоритет: змінна оточення > `.env` файл > значення за замовчуванням.

---

## Makefile

| Команда | Що робить |
|---------|-----------|
| `make up` | `docker compose up -d` — підняти всі контейнери |
| `make down` | `docker compose down` — зупинити |
| `make logs` | `docker compose logs -f` — логи в реальному часі |
| `make init-shards` | Ініціалізація MongoDB шардінгу (один раз) |
| `make dev` | Запуск бекенду зі стабами (без Docker) |
| `make test` | Запуск всіх тестів |
| `make install` | `pip install -r requirements.txt` |

---

## Bottleneck Analysis

```
  [ REDIS CACHE ]          =======>  100,000+ RPS  (Найширше)
  [ BACKEND API ]          =======>   10,000 RPS
  [ ELASTICSEARCH ]        =======>    3,000 RPS
  [ MONGODB WRITE ]        =======>    1,000 RPS
  [ GENERATOR (DATA) ]     =======>       10 RPS   (Найвужче)
```

Bottleneck — генератор даних (I/O bound, читання JSONL + fan-out у 3 БД). Redis cache найширше місце — повторні запити обслуговуються без звернення до ES.

---

## Стек технологій

| Компонент | Технологія | Версія |
|-----------|-----------|--------|
| Backend | Python + FastAPI | 3.12 / 0.115 |
| MongoDB | motor (async) | 3.6 |
| Elasticsearch | elasticsearch[async] | 8.12 |
| Neo4j | neo4j (async driver) | 5.25 |
| Redis | redis[hiredis] (async) | 5.2 |
| Frontend | Vanilla JS + CSS | — |
| Proxy | nginx | alpine |
| Container | Docker Compose | v2 |
| Validation | Pydantic | 2.9 |
| Testing | pytest + pytest-asyncio | 8.3 / 0.24 |
| HTTP client | httpx | 0.27 |
