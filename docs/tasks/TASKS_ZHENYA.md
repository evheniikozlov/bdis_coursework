# Таски — Женя (MongoDB + Redis)

## Гілки: `feature/mongodb`, `feature/redis`

---

## Швидкий старт

```bash
# 1. Клонувати та перейти на гілку
git clone git@github.com:evheniikozlov/bdis_coursework.git
cd bdis_coursework
git checkout feature/mongodb   # або feature/redis

# 2. Python 3.12+, створити venv
python -m venv .venv && source .venv/bin/activate

# 3. Встановити залежності
pip install -r requirements.txt

# 4. Скопіювати .env
cp .env.example .env
# Для локальної розробки змінити хости на localhost:
#   MONGO_URI=mongodb://localhost:27017
#   REDIS_URL=redis://localhost:6379/0

# 5. Запустити бекенд зі стабами (без Docker)
cd backend && USE_STUBS=true uvicorn app.main:app --reload --port 8000

# 6. Або підняти Docker + конкретну БД
docker compose up -d mongos mongo-configsvr mongo-shard1 mongo-shard2 mongo-shard3 redis
bash scripts/init_mongo_sharding.sh  # тільки раз, після першого запуску

# 7. Запустити тести
cd backend && python -m pytest tests/test_mongodb.py tests/test_redis.py -v
```

---

## Інтерфейси (що реалізувати)

Повні сигнатури — у файлі `backend/app/services/base.py`.
Приклад реалізації (стаби) — у `backend/app/services/stubs.py`.

---

## Правила мерджу

**Можна змінювати:**
- `backend/app/services/mongodb_service.py`
- `backend/app/services/redis_service.py`
- `backend/tests/test_mongodb.py`
- `backend/tests/test_redis.py`

**НЕ чіпати** (заморожені на `main`):
- `backend/app/models/*` — Pydantic моделі
- `backend/app/services/base.py` — ABC інтерфейси
- `backend/app/routers/*` — API endpoints
- `backend/app/dependencies.py` — DI
- `backend/app/main.py`
- `docker-compose.yml` (якщо треба змінити — через main)

Якщо потрібна зміна в моделях або base.py — повідомити тімліду, він зробить на main.

---

## Змінні оточення

| Змінна | Приклад | Опис |
|--------|---------|------|
| `MONGO_URI` | `mongodb://mongos:27017` | URI mongos (Docker) або `mongodb://localhost:27017` (локально) |
| `MONGO_DB` | `podcasts` | Назва бази даних |
| `REDIS_URL` | `redis://redis:6379/0` | URL Redis (Docker) або `redis://localhost:6379/0` (локально) |
| `USE_STUBS` | `false` | `true` = in-memory стаби, `false` = реальні БД |

В коді доступні як `settings.mongo_uri`, `settings.mongo_db`, `settings.redis_url` (через `from app.config import settings`).

---

## Приклад даних (JSONL)

Кожен рядок `data_generation/test_output.jsonl` — це один епізод:

```json
{
  "episode_id": "ep_0000000",
  "show_id": "show_0007",
  "show_title": "Beyond AI",
  "title": "All About machine learning",
  "description": "In the spotlight — machine learning and everything around it...",
  "topics": ["ml"],
  "host_ids": ["p_00026"],
  "guest_ids": ["p_00015"],
  "guest_names": ["Marcus Young"],
  "published": "2025-07-23",
  "year": 2025,
  "duration_sec": 2134,
  "language": "en",
  "format": "live",
  "live": {"platform": "Twitter Spaces", "viewer_peak": 9027, "chat_messages": 9811},
  "chapters": [{"start_sec": 0, "title": "Intro"}, {"start_sec": 266, "title": "Future Outlook"}],
  "location": {"city": "London", "venue": "Barbican Centre"},
  "transcript": "[Victor Green]: Hi and welcome to The Bold Tech Podcast...",
  "transcript_stats": {"word_count": 3825, "speaker_turns": 19}
}
```

**Увага:** Схема гетерогенна — різні епізоди мають різні опціональні поля (chapters, sponsors, ratings, transcript, live/video, topic-specific). Це обґрунтування MongoDB.

---

## MongoDB (`feature/mongodb`)

### Файл: `backend/app/services/mongodb_service.py`
### Тести: `backend/tests/test_mongodb.py`
### Пакет: `motor==3.6.0` (async MongoDB driver)

### Клас `MongoService(MongoServiceBase)`

Створити клас, що наслідує `MongoServiceBase` з `app.services.base`.
Колекція: `db.episodes`. Документи зберігаються "як є" з JSONL (dict → MongoDB document).

### Методи та типи повернення

| Метод | Return Type | Опис |
|-------|-------------|------|
| `startup()` | `None` | Підключення, створення індексів |
| `shutdown()` | `None` | Закрити клієнт |
| `create_episode(EpisodeCreate)` | `Episode` | `insert_one`, повернути Episode з тими ж даними |
| `get_episode(str)` | `EpisodeCard \| None` | `find_one({episode_id: id})`, None якщо не знайдено |
| `update_episode(str, dict)` | `Episode \| None` | `update_one($set)`, None якщо не знайдено |
| `delete_episode(str)` | `bool` | `delete_one`, True якщо видалено |
| `list_episodes(...)` | `PaginatedResponse[EpisodeListItem]` | `find` + фільтри + `skip/limit`, sort by `published` DESC |
| `get_show(str)` | `ShowDetail \| None` | Знайти всі епізоди з `show_id`, зібрати ShowDetail |
| `bulk_insert_episodes(list[dict])` | `int` | `insert_many(ordered=False)`, повернути кількість вставлених. Дублікати ігнорувати (try/except BulkWriteError) |
| `count_by_topic()` | `dict[str, int]` | `$unwind topics → $group → count` |
| `avg_duration_by_topic()` | `dict[str, float]` | `$unwind → $group → $avg duration_sec` |
| `total_count()` | `int` | `count_documents({})` |

### Завдання

- [ ] **1. MongoService клас** — підключення через `motor.motor_asyncio.AsyncIOMotorClient(settings.mongo_uri)`
- [ ] **2. startup()** — створити індекси:
  ```python
  await self.collection.create_index("episode_id", unique=True)
  await self.collection.create_index("show_id")
  await self.collection.create_index("topics")
  await self.collection.create_index("year")
  await self.collection.create_index("language")
  await self.collection.create_index("duration_sec")
  await self.collection.create_index("published")
  ```
- [ ] **3. CRUD** — create, get, update, delete
- [ ] **4. list_episodes** — побудувати `filter_query` dict:
  ```python
  q = {}
  if topic: q["topics"] = topic
  if year: q["year"] = year
  if language: q["language"] = language
  if min_duration or max_duration:
      q["duration_sec"] = {}
      if min_duration: q["duration_sec"]["$gte"] = min_duration
      if max_duration: q["duration_sec"]["$lte"] = max_duration
  ```
- [ ] **5. bulk_insert_episodes** — `insert_many(ordered=False)`, обгорнути в try/except для дублікатів
- [ ] **6. Агрегації** — pipeline з `$unwind` + `$group`
- [ ] **7. get_show** — зібрати інфо по show_id з колекції episodes
- [ ] **8. Шардінг** — перевірити `scripts/init_mongo_sharding.sh`, `db.episodes.getShardDistribution()`
- [ ] **9. Тести** — write, search positive/negative, bulk, filters, aggregations

### Корисні команди

```bash
# Підключитись до mongos
docker exec -it bdis_mongos mongosh

# Перевірити шардінг
use podcasts
db.episodes.getShardDistribution()
sh.status()

# Кількість документів
db.episodes.countDocuments()
```

---

## Redis (`feature/redis`)

### Файл: `backend/app/services/redis_service.py`
### Тести: `backend/tests/test_redis.py`
### Пакет: `redis[hiredis]==5.2.0` (async Redis client)

### Клас `RedisService(RedisServiceBase)`

### Методи та типи повернення

| Метод | Return Type | Опис |
|-------|-------------|------|
| `startup()` | `None` | Підключення `redis.asyncio.from_url(settings.redis_url)` |
| `shutdown()` | `None` | Закрити з'єднання |
| `get_cached(str)` | `Any \| None` | Нормалізувати ключ → `GET cache:<key>` → `json.loads`. None якщо miss |
| `set_cached(str, Any, ttl=300)` | `None` | Нормалізувати ключ → `SETEX cache:<key> ttl json.dumps(result)` |
| `invalidate(str)` | `int` | `SCAN` по `cache:*pattern*` → `DEL`, повернути кількість видалених |
| `incr_stat(str, int)` | `int` | `INCRBY stat:<key> amount`, повернути нове значення |
| `get_stats()` | `CacheStats` | `MGET stat:total_queries stat:cache_hits stat:cache_misses` → CacheStats |
| `set_generator_speed(int)` | `None` | `SET config:generator_speed <value>` |
| `get_generator_speed()` | `int` | `GET config:generator_speed`, default=100 |
| `normalize_query(str)` | `str` | lowercase → split → sort → join. Синхронний метод |

### Ключі в Redis

| Ключ | Тип | TTL | Опис |
|------|-----|-----|------|
| `cache:<normalized_query>` | string (JSON) | 300 сек | Кешований результат пошуку |
| `stat:total_queries` | integer | — | Лічильник запитів |
| `stat:cache_hits` | integer | — | Кількість cache hits |
| `stat:cache_misses` | integer | — | Кількість cache misses |
| `config:generator_speed` | integer | — | Швидкість генератора (записів/сек), default=100 |

### Завдання

- [ ] **1. RedisService клас** — підключення через `redis.asyncio.from_url(settings.redis_url)`
- [ ] **2. normalize_query** — `" ".join(sorted(query.lower().split()))`
- [ ] **3. Кеш** — get/set з нормалізацією ключа, prefix `cache:`
- [ ] **4. invalidate** — SCAN + DEL по паттерну
- [ ] **5. Лічильники** — INCRBY, MGET для статистики
- [ ] **6. Generator speed** — простий GET/SET
- [ ] **7. Тести** — cache, normalization, TTL, stats, speed

### Корисні команди

```bash
# Підключитись до Redis
docker exec -it bdis_redis redis-cli

# Подивитись всі ключі
KEYS *

# Перевірити кеш
GET cache:energy green
TTL cache:energy green

# Статистика
GET stat:total_queries
GET stat:cache_hits
```
