# MongoDB та Redis — документація реалізації

**Автор:** Женя (Yevhenii Kozlov)
**Файли:**
- `backend/app/services/mongodb_service.py` — сервіс MongoDB
- `backend/app/services/redis_service.py` — сервіс Redis
- `backend/tests/test_mongodb.py` — 22 тести MongoDB
- `backend/tests/test_redis.py` — 17 тестів Redis

---

## 1. MongoDB — основне сховище документів

### 1.1 Підключення та драйвер

| Параметр | Значення |
|----------|----------|
| Драйвер | `motor==3.6.0` (async обгортка над PyMongo) |
| Підключення | `AsyncIOMotorClient(settings.mongo_uri)` |
| База даних | `settings.mongo_db` (за замовчуванням `podcasts`) |
| Колекція | `episodes` |
| Shard key | `show_id` (hashed) — налаштовується через `scripts/init_mongo_sharding.sh` |

Motor — офіційний async-драйвер MongoDB для Python. Він обгортає синхронний PyMongo і інтегрується з asyncio event loop, що дозволяє виконувати запити до MongoDB без блокування.

### 1.2 Клас MongoService

```
MongoService(MongoServiceBase)
├── startup()              — підключення + створення 7 індексів
├── shutdown()             — закриття з'єднання
├── create_episode()       — insert_one
├── get_episode()          — find_one з проєкцією {_id: 0}
├── update_episode()       — find_one_and_update з $set
├── delete_episode()       — delete_one
├── list_episodes()        — find + фільтри + skip/limit + sort
├── get_show()             — агрегація інформації по show_id
├── bulk_insert_episodes() — insert_many(ordered=False)
├── count_by_topic()       — $unwind + $group pipeline
├── avg_duration_by_topic()— $unwind + $group + $avg pipeline
└── total_count()          — count_documents({})
```

### 1.3 Індекси

Створюються автоматично при `startup()`:

| Поле | Тип | Призначення |
|------|-----|-------------|
| `episode_id` | unique | Первинний ключ, пошук конкретного епізоду |
| `show_id` | regular | Пошук всіх епізодів подкасту, shard key |
| `topics` | multikey | Фільтрація за темами (масив) |
| `year` | regular | Фільтрація за роком |
| `language` | regular | Фільтрація за мовою |
| `duration_sec` | regular | Range-фільтр за тривалістю |
| `published` | regular | Сортування за датою публікації |

Multikey індекс на `topics` автоматично індексує кожен елемент масиву, що дозволяє ефективно шукати епізоди за будь-якою темою.

### 1.4 CRUD операції

**Create** (`create_episode`):
```python
data = episode.model_dump()       # Pydantic -> dict
await self._collection.insert_one(data)
return Episode(**data)
```
Pydantic модель `EpisodeCreate` серіалізується в dict і записується як MongoDB-документ. `_id` генерується автоматично.

**Read** (`get_episode`):
```python
doc = await self._collection.find_one(
    {"episode_id": episode_id}, {"_id": 0}
)
```
Проєкція `{"_id": 0}` виключає MongoDB-специфічне поле `_id` з результату, щоб dict коректно десеріалізувався в Pydantic-модель.

**Update** (`update_episode`):
```python
result = await self._collection.find_one_and_update(
    {"episode_id": episode_id},
    {"$set": updates},
    return_document=True,       # повернути оновлений документ
    projection={"_id": 0},
)
```
Використовується `find_one_and_update` замість окремих `update_one` + `find_one` — це атомарна операція, яка гарантує консистентність.

**Delete** (`delete_episode`):
```python
result = await self._collection.delete_one({"episode_id": episode_id})
return result.deleted_count > 0
```

### 1.5 Фільтрація та пагінація

Метод `list_episodes` будує MongoDB-запит динамічно:

```python
q = {}
if topic:        q["topics"] = topic              # точна відповідність в масиві
if year:         q["year"] = year                  # точна відповідність
if language:     q["language"] = language           # точна відповідність
if min_duration: q["duration_sec"]["$gte"] = min_duration  # range
if max_duration: q["duration_sec"]["$lte"] = max_duration  # range
```

Пагінація через `skip/limit`:
- `skip = (page - 1) * page_size` — пропустити попередні сторінки
- `.limit(page_size)` — обмежити кількість результатів
- `.sort("published", -1)` — сортування за датою (нові першими)

`count_documents(q)` виконується з тим же фільтром для підрахунку загальної кількості.

### 1.6 Bulk insert

```python
async def bulk_insert_episodes(self, episodes: list[dict]) -> int:
    if not episodes:
        return 0
    try:
        result = await self._collection.insert_many(episodes, ordered=False)
        return len(result.inserted_ids)
    except BulkWriteError as e:
        return e.details.get("nInserted", 0)
```

- `ordered=False` — MongoDB продовжує вставку навіть якщо деякі документи дублікати (не зупиняється на першій помилці)
- `BulkWriteError` перехоплюється для підрахунку фактично вставлених документів (поле `nInserted`)

### 1.7 Агрегаційні pipeline

**Кількість епізодів за темами** (`count_by_topic`):
```python
pipeline = [
    {"$unwind": "$topics"},                            # розгортаємо масив topics
    {"$group": {"_id": "$topics", "count": {"$sum": 1}}}  # групуємо та рахуємо
]
```

`$unwind` створює окремий документ для кожного елемента масиву `topics`. Наприклад, епізод з `topics: ["ml", "science"]` стає двома документами. Після цього `$group` рахує кількість по кожній темі.

**Середня тривалість за темами** (`avg_duration_by_topic`):
```python
pipeline = [
    {"$unwind": "$topics"},
    {"$group": {"_id": "$topics", "avg": {"$avg": "$duration_sec"}}}
]
```

Аналогічний pipeline, але замість `$sum` використовується `$avg` для обчислення середнього значення `duration_sec`.

### 1.8 get_show

Оскільки окремої колекції `shows` немає (всі дані зберігаються в колекції `episodes`), метод `get_show` агрегує інформацію про подкаст з його епізодів:

1. `find({"show_id": show_id})` — знаходить всі епізоди подкасту
2. Сортує за `published` DESC
3. З першого (найновішого) епізоду бере `show_title`, `topics`, `host_ids`
4. Формує список `recent_episodes` (до 10 останніх)
5. Рахує `episode_count`

### 1.9 Шардінг

Шардінг налаштовується через `scripts/init_mongo_sharding.sh`:

```
                ┌─────────────┐
                │   mongos     │  :27017 (router)
                └──┬──┬──┬────┘
                   │  │  │
                ┌──▼┐┌▼─┐┌▼──┐
                │S1 ││S2││S3 │   3 шарди
                └───┘└──┘└───┘
Shard key: show_id (hashed)
```

**Чому `show_id` (hashed):**
- Hashed розподіл забезпечує рівномірне навантаження на всі 3 шарди
- Запити `get_show(show_id)` виконуються на одному шарді (targeted query)
- `episode_id` не підходить як shard key — він монотонно зростає, що призвело б до hot spot на останньому шарді

**Перевірка розподілу:**
```bash
docker exec -it bdis_mongos mongosh
use podcasts
db.episodes.getShardDistribution()
sh.status()
```

---

## 2. Redis — кеш та стан

### 2.1 Підключення та драйвер

| Параметр | Значення |
|----------|----------|
| Драйвер | `redis[hiredis]==5.2.0` (async, з C-парсером hiredis) |
| Підключення | `redis.asyncio.from_url(settings.redis_url, decode_responses=True)` |
| DB (prod) | 0 |
| DB (тести) | 15 (ізольована) |

`decode_responses=True` означає, що Redis повертає рядки (`str`) замість байтів (`bytes`).

### 2.2 Клас RedisService

```
RedisService(RedisServiceBase)
├── startup()             — підключення до Redis
├── shutdown()            — закриття з'єднання
├── normalize_query()     — нормалізація ключа (sync)
├── get_cached()          — GET cache:<key> → json.loads
├── set_cached()          — SETEX cache:<key> ttl json
├── invalidate()          — SCAN + DEL по паттерну
├── incr_stat()           — INCRBY stat:<key>
├── get_stats()           — MGET stat:* → CacheStats
├── set_generator_speed() — SET config:generator_speed
└── get_generator_speed() — GET config:generator_speed (default=100)
```

### 2.3 Нормалізація запитів

```python
def normalize_query(self, query: str) -> str:
    return " ".join(sorted(query.lower().split()))
```

Це ключовий метод для ефективного кешування. Перетворення:

| Вхід | Вихід |
|------|-------|
| `"Green Energy"` | `"energy green"` |
| `"Machine LEARNING Deep"` | `"deep learning machine"` |
| `"  hello   world  "` | `"hello world"` |
| `"Python"` | `"python"` |

Метод синхронний (не async), оскільки це чисте обчислення без I/O.

**Навіщо:** Користувач може ввести "Green Energy" або "energy green" — це семантично однаковий запит. Без нормалізації кожен варіант створив би окремий кеш-ключ і окремий запит до Elasticsearch.

### 2.4 Кешування пошукових результатів

**Структура ключів:** `cache:<normalized_query>`

**set_cached:**
```python
key = f"cache:{self.normalize_query(query)}"
await self._redis.setex(key, ttl, json.dumps(result))
```
- `SETEX` — атомарна команда, що одночасно встановлює значення і TTL
- Результат серіалізується в JSON (Redis зберігає рядки)
- TTL за замовчуванням = 300 секунд (5 хвилин)

**get_cached:**
```python
key = f"cache:{self.normalize_query(query)}"
raw = await self._redis.get(key)
return json.loads(raw) if raw else None
```
- Якщо ключ не існує або TTL закінчився — повертає `None` (cache miss)
- Якщо ключ є — десеріалізує JSON назад в Python dict

### 2.5 Інвалідація кешу

```python
async def invalidate(self, pattern: str) -> int:
    count = 0
    async for key in self._redis.scan_iter(match=f"cache:*{pattern}*"):
        await self._redis.delete(key)
        count += 1
    return count
```

- `SCAN` замість `KEYS` — не блокує Redis при великій кількості ключів
- `scan_iter` повертає async iterator, що автоматично робить pagination по курсору
- Паттерн `cache:*{pattern}*` знаходить всі кеш-ключі, що містять заданий текст

**Приклад:** `invalidate("ml")` видалить ключі `cache:learning ml topic`, `cache:deep ml` тощо.

### 2.6 Лічильники статистики

**Інкремент** (`incr_stat`):
```python
await self._redis.incrby(f"stat:{key}", amount)
```
`INCRBY` — атомарна операція, безпечна для конкурентних запитів (не потрібен lock).

**Отримання статистики** (`get_stats`):
```python
values = await self._redis.mget(
    "stat:total_queries", "stat:cache_hits", "stat:cache_misses"
)
```
`MGET` — одна команда для отримання трьох значень (замість трьох окремих `GET`). Зменшує кількість round-trips до Redis.

Hit rate обчислюється як `hits / total` (або 0.0 якщо total = 0).

### 2.7 Конфігурація генератора

```python
# SET
await self._redis.set("config:generator_speed", records_per_sec)

# GET (з default)
val = await self._redis.get("config:generator_speed")
return int(val) if val is not None else 100
```

Простий key-value для збереження швидкості генератора. Значення за замовчуванням — 100 записів/сек.

### 2.8 Схема ключів у Redis

```
cache:energy green          → '{"hits": [...], "total": 5}'    TTL: 300s
cache:deep learning ml      → '{"hits": [...], "total": 12}'   TTL: 300s
stat:total_queries          → '1523'                            permanent
stat:cache_hits             → '1104'                            permanent
stat:cache_misses           → '419'                             permanent
config:generator_speed      → '500'                             permanent
```

---

## 3. Тести

### 3.1 Стратегія тестування

Тести працюють з **реальними БД** (не стабами), оскільки мета — перевірити взаємодію з конкретним драйвером та командами MongoDB/Redis.

При відсутності БД (наприклад, CI без Docker) тести **автоматично пропускаються** через `pytest.mark.skipif`.

### 3.2 Перевірка доступності

**MongoDB:** Виконується реальна операція `insert_one` (не просто `ping`, який проходить навіть без авторизації):
```python
_db.probe.insert_one({"_probe": True})
_db.probe.drop()
```

**Redis:** Виконується `ping()` на ізольованій базі DB 15:
```python
_r = aioredis.from_url("redis://localhost:6379/15")
asyncio.get_event_loop().run_until_complete(_r.ping())
```

### 3.3 Ізоляція тестів

| БД | Ізоляція |
|----|----------|
| MongoDB | Окрема база `podcasts_test`, `delete_many({})` перед і після кожного тесту |
| Redis | Окрема DB 15, `FLUSHDB` перед і після кожного тесту |

Тести не впливають на production-дані та не залежать один від одного.

### 3.4 Покриття тестами — MongoDB (22 тести)

**CRUD (6 тестів):**
| Тест | Що перевіряє |
|------|-------------|
| `test_create_and_get` | Запис + читання, перевірка всіх полів |
| `test_get_nonexistent` | Пошук неіснуючого → `None` |
| `test_update` | Оновлення полів title та duration_sec |
| `test_update_nonexistent` | Оновлення неіснуючого → `None` |
| `test_delete` | Видалення + перевірка що більше не існує |
| `test_delete_nonexistent` | Видалення неіснуючого → `False` |

**Bulk insert (3 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_bulk_insert` | Вставка 5 документів, перевірка count |
| `test_bulk_insert_duplicates_ignored` | Повторна вставка → 0 нових, total без змін |
| `test_bulk_insert_empty` | Порожній список → 0 |

**Фільтрація (7 тестів):**
| Тест | Що перевіряє |
|------|-------------|
| `test_list_all` | Всі 5 епізодів без фільтрів |
| `test_filter_by_topic` | topic="ml" → 3 результати |
| `test_filter_by_year` | year=2023 → 1 результат |
| `test_filter_by_language` | language="uk" → 1 результат |
| `test_filter_by_duration` | min=3000, max=4000 → 2 результати |
| `test_pagination` | page_size=2, перевірка 3 сторінок |
| `test_sorted_by_published_desc` | Результати відсортовані за датою (нові першими) |

**Агрегації (3 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_count_by_topic` | ml=3, science=2 |
| `test_avg_duration_by_topic` | ml≈3000, science≈3000 |
| `test_total_count` | 0 → bulk → 5 |

**get_show (3 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_get_show` | show_id, show_title, episode_count=3 |
| `test_get_show_nonexistent` | Неіснуючий show → `None` |
| `test_get_show_recent_episodes` | 3 епізоди, відсортовані DESC |

### 3.5 Покриття тестами — Redis (17 тестів)

**Нормалізація (5 тестів):**
| Тест | Що перевіряє |
|------|-------------|
| `test_basic` | "Green Energy" → "energy green" |
| `test_already_sorted` | "alpha beta" → "alpha beta" |
| `test_mixed_case` | "Machine LEARNING Deep" → "deep learning machine" |
| `test_single_word` | "Python" → "python" |
| `test_extra_spaces` | "  hello   world  " → "hello world" |

**Кеш (4 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_set_and_get` | Запис та читання JSON-об'єкта |
| `test_normalized_key_match` | "Green Energy" і "energy green" → один кеш |
| `test_cache_miss` | Неіснуючий запит → `None` |
| `test_ttl` | TTL=1s, після sleep(1.5) → `None` |

**Інвалідація (2 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_invalidate_by_pattern` | Видалення 2 з 3 ключів по паттерну "ml" |
| `test_invalidate_no_match` | Неіснуючий паттерн → 0 видалень |

**Статистика (3 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_incr_stat` | 1 → 2 → 7 (інкремент на різні значення) |
| `test_get_stats_empty` | Порожня статистика (всі нулі) |
| `test_get_stats_with_data` | total=10, hits=7, misses=3, hit_rate≈0.7 |

**Generator speed (3 тести):**
| Тест | Що перевіряє |
|------|-------------|
| `test_default_speed` | default=100 (коли ключ не встановлений) |
| `test_set_and_get_speed` | SET 500 → GET 500 |
| `test_update_speed` | SET 200 → SET 50 → GET 50 |

---

## 4. Запуск

### Локально зі стабами (без Docker)

```bash
cd backend
USE_STUBS=true uvicorn app.main:app --reload --port 8000
```

### З реальними БД (Docker)

```bash
# Підняти MongoDB + Redis
docker compose up -d mongos mongo-configsvr mongo-shard1 mongo-shard2 mongo-shard3 redis

# Ініціалізувати шардінг (тільки раз)
bash scripts/init_mongo_sharding.sh

# Запустити бекенд
cd backend
USE_STUBS=false uvicorn app.main:app --reload --port 8000
```

### Тести

```bash
cd backend

# Всі тести (API на стабах + MongoDB/Redis пропускаються якщо БД немає)
python -m pytest tests/ -v

# Тільки MongoDB і Redis тести (потрібні Docker-контейнери)
python -m pytest tests/test_mongodb.py tests/test_redis.py -v
```

---

## 5. Прийняті рішення та обґрунтування

| Рішення | Альтернатива | Чому так |
|---------|-------------|---------|
| `find_one_and_update` замість `update_one + find_one` | Два окремих запити | Атомарна операція, без race condition |
| `insert_many(ordered=False)` | `ordered=True` | Продовжує вставку після дублікатів |
| `BulkWriteError` catch для підрахунку | Перевірка кожного документа окремо | Одна операція замість N |
| `scan_iter` замість `KEYS` | `KEYS cache:*` | KEYS блокує Redis при великій кількості ключів |
| `SETEX` замість `SET + EXPIRE` | Дві команди | Атомарна операція |
| `MGET` замість 3x `GET` | Три окремих GET | Один round-trip замість трьох |
| Проєкція `{"_id": 0}` | Видалення `_id` після отримання | Менше трафіку, чистіший dict для Pydantic |
| Redis DB 15 для тестів | Prefix ізоляція | `FLUSHDB` безпечно очищає тільки тестові дані |
| `decode_responses=True` | Ручне декодування bytes | Менше бойлерплейту, Redis повертає str |
