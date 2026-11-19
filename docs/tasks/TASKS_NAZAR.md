# Таски — Назар (Elasticsearch)

## Гілка: `feature/elasticsearch`

---

## Швидкий старт

```bash
# 1. Клонувати та перейти на гілку
git clone git@github.com:evheniikozlov/bdis_coursework.git
cd bdis_coursework
git checkout feature/elasticsearch

# 2. Python 3.12+, створити venv
python -m venv .venv && source .venv/bin/activate

# 3. Встановити залежності
pip install -r requirements.txt

# 4. Скопіювати .env
cp .env.example .env
# Для локальної розробки змінити:
#   ELASTIC_URL=http://localhost:9200
#   USE_STUBS=false

# 5. Запустити бекенд зі стабами (без Docker, для перевірки)
cd backend && USE_STUBS=true uvicorn app.main:app --reload --port 8000

# 6. Або підняти Elasticsearch в Docker
docker compose up -d elasticsearch
# Зачекати ~30 сек, потім перевірити:
curl http://localhost:9200   # має повернути JSON з version

# 7. Запустити тести
cd backend && python -m pytest tests/test_elasticsearch.py -v
```

---

## Інтерфейс (що реалізувати)

Повні сигнатури — у файлі `backend/app/services/base.py` → клас `ElasticServiceBase`.
Приклад реалізації (стаби) — у `backend/app/services/stubs.py` → клас `ElasticServiceStub`.

---

## Правила мерджу

**Можна змінювати:**
- `backend/app/services/elasticsearch_service.py`
- `backend/tests/test_elasticsearch.py`

**НЕ чіпати:**
- `backend/app/models/*`, `backend/app/services/base.py`, `backend/app/routers/*`
- `backend/app/dependencies.py`, `backend/app/main.py`, `docker-compose.yml`

Якщо потрібна зміна в моделях або base.py — повідомити тімліду.

---

## Змінні оточення

| Змінна | Приклад | У коді |
|--------|---------|--------|
| `ELASTIC_URL` | `http://elasticsearch:9200` (Docker) або `http://localhost:9200` (локально) | `settings.elastic_url` |
| `USE_STUBS` | `false` | `settings.use_stubs` |

---

## Приклад даних (що індексувати)

Кожен епізод — JSON з такими полями (не всі є в кожному документі):

```json
{
  "episode_id": "ep_0000002",
  "show_id": "show_0000",
  "show_title": "The Bold Tech Podcast",
  "title": "transformers: A Deep Dive",
  "description": "The main topic today: transformers and reinforcement learning...",
  "topics": ["ml"],
  "host_ids": ["p_00033"],
  "guest_ids": ["p_00004"],
  "guest_names": ["Alex Thompson"],
  "published": "2023-11-04",
  "year": 2023,
  "duration_sec": 2362,
  "language": "en",
  "transcript": "[Victor Green]: Hi and welcome... [Alex Thompson]: Deep neural networks..."
}
```

**Ключові поля для пошуку:** `title`, `description`, `transcript` (3000-8000 слів), `show_title`, `guest_names`.
**Поля для фільтрів (facets):** `topics` (keyword[]), `year` (integer), `language` (keyword).

---

## Файл: `backend/app/services/elasticsearch_service.py`
## Тести: `backend/tests/test_elasticsearch.py`
## Пакет: `elasticsearch[async]==8.12.0`

### Клас `ElasticService(ElasticServiceBase)`

### Методи та типи повернення

| Метод | Return Type | Опис |
|-------|-------------|------|
| `startup()` | `None` | Підключення, створення індексу з маппінгом |
| `shutdown()` | `None` | Закрити клієнт (`await self.client.close()`) |
| `index_episode(dict)` | `None` | Індексувати 1 документ |
| `bulk_index_episodes(list[dict])` | `int` | Bulk індексація, повернути кількість |
| `search(SearchRequest)` | `SearchResponse` | Multi-match + highlight + facets |
| `suggest(str, str)` | `list[Suggestion]` | Автодоповнення по prefix |
| `total_indexed()` | `int` | Кількість документів в індексі |

### Pydantic моделі (з `app.models.search`)

```python
class SearchRequest:
    query: str                  # Текст пошуку
    topic: str | None = None    # Фільтр по темі
    year: int | None = None     # Фільтр по року
    language: str | None = None # Фільтр по мові
    page: int = 1
    page_size: int = 20

class SearchHit:
    episode_id: str
    show_title: str
    title: str
    topics: list[str] = []
    published: str = ""
    duration_sec: int = 0
    score: float = 0.0                      # _score з ES
    highlights: dict[str, list[str]] = {}   # {"title": ["<em>ML</em> intro"], "description": [...]}

class SearchResponse:
    hits: list[SearchHit]
    total: int
    page: int
    page_size: int
    facets: dict[str, dict[str, int]] = {}  # {"topics": {"ml": 120, "science": 85}, "year": {"2024": 50}}

class Suggestion:
    text: str
    score: float = 0.0
```

---

## Завдання

### 1. startup() — створити індекс з маппінгом

Назва індексу: `podcasts_episodes`

```python
from elasticsearch import AsyncElasticsearch

self.client = AsyncElasticsearch(settings.elastic_url)
INDEX = "podcasts_episodes"

mapping = {
    "mappings": {
        "properties": {
            "episode_id": {"type": "keyword"},
            "show_id": {"type": "keyword"},
            "show_title": {"type": "text", "analyzer": "standard"},
            "title": {"type": "text", "analyzer": "standard"},
            "description": {"type": "text", "analyzer": "standard"},
            "transcript": {"type": "text", "analyzer": "standard"},
            "guest_names": {"type": "text"},
            "topics": {"type": "keyword"},
            "year": {"type": "integer"},
            "language": {"type": "keyword"},
            "duration_sec": {"type": "integer"},
            "published": {"type": "date", "format": "yyyy-MM-dd"}
        }
    }
}

# Створити якщо не існує
if not await self.client.indices.exists(index=INDEX):
    await self.client.indices.create(index=INDEX, body=mapping)
```

### 2. index_episode

```python
await self.client.index(index=INDEX, id=episode["episode_id"], document={
    "episode_id": episode["episode_id"],
    "show_title": episode.get("show_title", ""),
    "title": episode.get("title", ""),
    "description": episode.get("description", ""),
    "transcript": episode.get("transcript", ""),
    "guest_names": " ".join(episode.get("guest_names", [])),
    "topics": episode.get("topics", []),
    "year": episode.get("year"),
    "language": episode.get("language", ""),
    "duration_sec": episode.get("duration_sec", 0),
    "published": episode.get("published", ""),
})
```

### 3. bulk_index_episodes — `helpers.async_bulk`

### 4. search — multi_match + highlight + aggs

```python
body = {
    "query": {
        "bool": {
            "must": [{
                "multi_match": {
                    "query": request.query,
                    "fields": ["title^3", "description^2", "transcript", "show_title", "guest_names"],
                    "fuzziness": "AUTO"
                }
            }],
            "filter": []  # додати term фільтри по topic, year, language
        }
    },
    "highlight": {
        "fields": {
            "title": {},
            "description": {"fragment_size": 150},
            "transcript": {"fragment_size": 200}
        }
    },
    "aggs": {
        "topics": {"terms": {"field": "topics"}},
        "years": {"terms": {"field": "year"}}
    },
    "from": (request.page - 1) * request.page_size,
    "size": request.page_size
}
```

Конвертувати ES response → `SearchResponse`:
- `hit["_source"]` → SearchHit fields
- `hit["_score"]` → score
- `hit.get("highlight", {})` → highlights (ES повертає `<em>` теги)
- `response["aggregations"]` → facets

### 5. suggest — prefix query

```python
body = {
    "query": {"prefix": {field: {"value": prefix.lower()}}},
    "size": 5,
    "_source": [field]
}
```

### 6. total_indexed

```python
result = await self.client.count(index=INDEX)
return result["count"]
```

---

## Тести (`test_elasticsearch.py`)

```python
# Фікстура: підключення до тестового індексу
# Використовувати окремий індекс для тестів: "podcasts_episodes_test"
# Після тестів: видалити індекс

# Тест на запис:
# - index_episode → refresh → total_indexed() == 1

# Тест пошуку позитивний:
# - index з унікальним словом "XYZUNIQUE123"
# - search("XYZUNIQUE123") → total >= 1, episode_id matches

# Тест пошуку негативний:
# - search("АБВГДЕЖЗНЕІСНУЄ") → total == 0, hits empty

# Тест highlighting:
# - search з словом що є в title → highlights["title"] містить <em>

# Тест facets:
# - index 2 docs з різними topics → search → facets["topics"] має обидва

# Тест suggest:
# - index doc з title "Machine Learning Basics"
# - suggest("mach") → results contain "Machine Learning Basics"
```

---

## Корисні команди

```bash
# Перевірити що ES працює
curl http://localhost:9200

# Подивитись індекс
curl http://localhost:9200/podcasts_episodes/_mapping?pretty

# Пошук напряму
curl -X POST 'http://localhost:9200/podcasts_episodes/_search?pretty' \
  -H 'Content-Type: application/json' \
  -d '{"query": {"multi_match": {"query": "neural network", "fields": ["title", "description"]}}}'

# Кількість документів
curl http://localhost:9200/podcasts_episodes/_count

# Видалити індекс (для тестів)
curl -X DELETE http://localhost:9200/podcasts_episodes_test
```
