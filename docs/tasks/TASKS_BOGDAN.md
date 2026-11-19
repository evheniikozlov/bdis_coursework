# Таски — Богдан (Frontend)

## Гілка: `feature/frontend`

---

## Швидкий старт

```bash
# 1. Клонувати та перейти на гілку
git clone git@github.com:evheniikozlov/bdis_coursework.git
cd bdis_coursework
git checkout feature/frontend

# 2. Запустити бекенд зі стабами (БЕЗ Docker, без Python venv для фронтенду)
cd backend
pip install -r ../requirements.txt  # або через venv
USE_STUBS=true uvicorn app.main:app --reload --port 8000

# 3. Відкрити frontend
# Варіант А: просто відкрити frontend/index.html в браузері (API через localhost:8000)
# Варіант Б: через Docker (nginx проксує /api/ на backend:8000)
docker compose up -d frontend backend

# 4. Перевірити API в браузері
# http://localhost:8000/api/health — health check
# http://localhost:8000/api/stats — статистика
# http://localhost:8000/api/episodes?page=1&page_size=5 — список епізодів
```

**Важливо:** Для розробки UI не потрібен Docker та реальні БД. Стаби (`USE_STUBS=true`) повертають in-memory дані — UI повністю функціональний.

---

## Структура файлів фронтенду

```
frontend/
  index.html          # Головна сторінка (панелі: генератор, статистика, пошук, епізоди)
  css/
    style.css          # Стилі (grid layout, responsive)
  js/
    api.js             # Обгортка fetch() для всіх API endpoints (вже готова)
    app.js             # Головна логіка UI, event listeners (базова версія готова)
  nginx.conf           # Nginx конфігурація (проксі /api/ на бекенд)
```

`api.js` вже містить всі необхідні методи для API. `app.js` містить базовий каркас — його потрібно розширити.

---

## Правила мерджу

**Можна змінювати:**
- `frontend/` — вся директорія (HTML, CSS, JS)

**НЕ чіпати:**
- `backend/` — весь бекенд
- `docker-compose.yml` (якщо треба змінити — через тімліда)

---

## Готовий API клієнт (`js/api.js`)

Всі методи вже реалізовані:

```javascript
// Stats
api.getStats()                         // → SystemStats

// Generator
api.setSpeed(500)                      // → {speed: 500}
api.getSpeed()                         // → {speed: 100}
api.startGenerator()                   // → {status: "started"}
api.stopGenerator()                    // → {status: "stopped"}

// Episodes (MongoDB)
api.listEpisodes({page: 1, page_size: 20, topic: "ml", year: 2024})  // → PaginatedResponse
api.getEpisode("ep_0000001")           // → EpisodeCard

// Search (Elasticsearch)
api.search("neural network", {topic: "ml", year: 2024})  // → SearchResponse
api.suggest("mach")                    // → [Suggestion, ...]

// People (Neo4j)
api.getPerson("p_00001")               // → PersonDetail

// Recommendations (Neo4j)
api.recommendByTopic("show_0001")      // → [{show_id, show_title, topics}, ...]
api.recommendByGuest("ep_0000001")     // → [{episode_id, title, show_title}, ...]
```

---

## Формати відповідей API

### GET /api/stats → SystemStats

```json
{
  "total_records": 150,
  "mongo_count": 150,
  "elastic_count": 150,
  "neo4j_nodes": {"persons": 80, "episodes": 150, "shows": 20},
  "cache": {
    "total_queries": 42,
    "cache_hits": 15,
    "cache_misses": 27,
    "hit_rate": 0.357
  },
  "generator": {
    "running": true,
    "speed": 100,
    "total_loaded": 150
  }
}
```

### GET /api/episodes?page=1&page_size=20&topic=ml → PaginatedResponse

```json
{
  "items": [
    {
      "episode_id": "ep_0000001",
      "show_id": "show_0001",
      "show_title": "The Bold Tech Podcast",
      "title": "All About Machine Learning",
      "topics": ["ml"],
      "published": "2024-06-15",
      "duration_sec": 2400,
      "language": "en",
      "guest_names": ["Alex Thompson"]
    }
  ],
  "total": 85,
  "page": 1,
  "page_size": 20,
  "pages": 5
}
```

### GET /api/episodes/{id} → EpisodeCard

```json
{
  "episode_id": "ep_0000001",
  "show_id": "show_0001",
  "show_title": "The Bold Tech Podcast",
  "title": "All About Machine Learning",
  "description": "In the spotlight — machine learning...",
  "topics": ["ml"],
  "host_ids": ["p_00033"],
  "guest_ids": ["p_00004"],
  "guest_names": ["Alex Thompson"],
  "published": "2024-06-15",
  "year": 2024,
  "duration_sec": 2400,
  "language": "en",
  "transcript": "[Victor Green]: Hi and welcome...",
  "chapters": [{"start_sec": 0, "title": "Intro"}, {"start_sec": 300, "title": "Main Topic"}],
  "sponsors": [{"name": "TechCorp", "url": "https://example.com", "promo_code": "PODCAST20"}],
  "ratings": {"score": 4.5, "count": 120, "source": "Apple Podcasts"}
}
```

### POST /api/search → SearchResponse

Request: `{"query": "neural network", "topic": "ml", "year": 2024, "page": 1, "page_size": 20}`

```json
{
  "hits": [
    {
      "episode_id": "ep_0000001",
      "show_title": "The Bold Tech Podcast",
      "title": "All About Machine Learning",
      "topics": ["ml"],
      "published": "2024-06-15",
      "duration_sec": 2400,
      "score": 12.5,
      "highlights": {
        "title": ["All About <em>Machine Learning</em>"],
        "description": ["...explores <em>neural network</em> architectures..."],
        "transcript": ["...<em>neural networks</em> have revolutionized..."]
      }
    }
  ],
  "total": 15,
  "page": 1,
  "page_size": 20,
  "facets": {
    "topics": {"ml": 120, "science": 85, "startups": 42},
    "years": {"2024": 50, "2023": 35, "2025": 20}
  }
}
```

**Highlights:** Elasticsearch повертає `<em>` теги навколо знайдених слів. CSS клас `.search-hit em` вже стилізує їх (жовтий фон).

### GET /api/search/suggest?q=mach → list[Suggestion]

```json
[
  {"text": "Machine Learning Basics", "score": 1.0},
  {"text": "Machine Vision", "score": 0.8}
]
```

### GET /api/people/{id} → PersonDetail

```json
{
  "person_id": "p_00004",
  "name": "Alex Thompson",
  "hosted_shows": [],
  "guest_appearances": [
    {
      "episode_id": "ep_0000001",
      "title": "All About Machine Learning",
      "show_title": "The Bold Tech Podcast",
      "published": "2024-06-15"
    }
  ],
  "total_appearances": 1
}
```

### GET /api/recommendations/by-topic/{show_id} → list[dict]

```json
[
  {"show_id": "show_0005", "show_title": "AI Weekly", "common": ["ml", "science"]},
  {"show_id": "show_0012", "show_title": "Data Science Hour", "common": ["ml"]}
]
```

### GET /api/recommendations/by-guest/{episode_id} → list[dict]

```json
[
  {"episode_id": "ep_0000042", "title": "Deep Learning Tips", "show_title": "AI Weekly", "guest_name": "Alex Thompson"}
]
```

### GET /api/shows/{id} → ShowDetail

```json
{
  "show_id": "show_0001",
  "show_title": "The Bold Tech Podcast",
  "topics": ["ml", "startups"],
  "host_ids": ["p_00033"],
  "host_names": ["Victor Green"],
  "episode_count": 25,
  "recent_episodes": [
    {"episode_id": "ep_0000001", "title": "All About ML", "published": "2024-06-15", "duration_sec": 2400}
  ]
}
```

---

## Завдання

### 1. Панель керування генератором

**Що вже є:** Слайдер (1-5000), кнопки Start/Stop, відображення значення, debounce на 300ms.

**Що додати:**
- Візуальна індикація стану генератора (running/stopped) — колір кнопки або текст статусу
- Оновлення стану зі `stats.generator.running` (polling вже є)
- Відображення `stats.generator.total_loaded` — скільки записів завантажено
- Блокування кнопок при відповідному стані (Start неактивний коли running=true)

### 2. Статистика в реальному часі

**Що вже є:** Grid з 6 лічильниками, polling `/api/stats` кожну секунду.

**Що додати:**
- Додати лічильник Generator Speed та Total Loaded
- Показати статус генератора (Running / Stopped)
- **(Бонус, +3 бали)** Графіки навантаження (Chart.js або canvas). Наприклад:
  - Графік кількості записів у часі (MongoDB count кожну секунду)
  - Графік cache hit rate у часі

### 3. Пошук

**Що вже є:** Input + кнопка, POST `/api/search`, рендер результатів з highlighting.

**Що додати:**
- Фільтр по мові (`language`): дропдаун uk/en
- Range slider для тривалості (5 хв — 180 хв, `min_duration`/`max_duration` в секундах)
- Відображення `facets` — кількість результатів по темах та роках (sidebar або tags)
- Відображення `score` пошуку
- **(Бонус)** Автодоповнення: при вводі тексту (debounce 300ms) → `api.suggest(query)` → dropdown зі suggestions

### 4. Фільтрація епізодів

**Що вже є:** Дропдауни topic/year, зміна перезавантажує список.

**Що додати:**
- Дропдаун мови (uk, en)
- Range slider тривалості (мін/макс хвилин). Конвертація: хвилини * 60 = секунди
- Query params: `api.listEpisodes({topic, year, language, min_duration, max_duration})`

### 5. Список епізодів

**Що вже є:** Рендер списку з пагінацією (prev/next).

**Що додати:**
- Клік по епізоду → відкрити картку епізоду (нова секція або модальне вікно)
- `api.getEpisode(episode_id)` → рендер повної інформації

### 6. Картка епізоду

**Що створити:**
- Секція або модальне вікно з повною інформацією:
  - title, show_title, description
  - Теги тем
  - Дата, тривалість, мова
  - Chapters як таймлайн (якщо є): `chapters[].start_sec` → "00:00 — Intro, 05:00 — Main Topic"
  - Sponsors (якщо є): назва + промо-код
  - Ratings (якщо є): score/count
  - Transcript з розділенням по спікерах (формат: `[Speaker Name]: text...`)
  - Кнопки/лінки:
    - Гості: клік на guest_name → сторінка гостя
    - "Інші епізоди з цим гостем" → `api.recommendByGuest(episode_id)`

### 7. Сторінка гостя

**Що створити:**
- `api.getPerson(person_id)` → рендер:
  - Ім'я
  - Список підкастів де ведучий (`hosted_shows`)
  - Список всіх появ (`guest_appearances`) — клік → картка епізоду
  - Кількість появ (`total_appearances`)

### 8. Рекомендації

**Що створити:**
- На сторінці show/епізоду:
  - Блок "Схожі подкасти" → `api.recommendByTopic(show_id)` → список з common topics
  - Блок "Інші епізоди з цим гостем" → `api.recommendByGuest(episode_id)` → список

### 9. Стилі

**Що вже є:** Базовий CSS з grid layout, responsive, `.topic-tag`, `.search-hit em` highlighting.

**Що додати:**
- Стилі для нових секцій (картка епізоду, сторінка гостя, рекомендації)
- Модальне вікно або нова секція для деталей
- Responsive: працює на десктопі та мобільному
- **Не потрібен красивий дизайн — потрібна функціональність**

---

## API endpoints для фронтенду (повна таблиця)

| Метод | Шлях | Опис |
|-------|------|------|
| GET | `/api/health` | Health check |
| GET | `/api/stats` | Статистика системи (polling кожну секунду) |
| POST | `/api/generator/speed` | Встановити швидкість `{"speed": 500}` |
| GET | `/api/generator/speed` | Поточна швидкість `{"speed": 100}` |
| POST | `/api/generator/start` | Запустити генератор `{"status": "started"}` |
| POST | `/api/generator/stop` | Зупинити генератор `{"status": "stopped"}` |
| GET | `/api/episodes?topic=ml&year=2024&language=en&min_duration=300&max_duration=7200&page=1&page_size=20` | Список епізодів з фільтрами |
| GET | `/api/episodes/{id}` | Картка епізоду (повна інформація) |
| POST | `/api/search` | Пошук `{"query": "...", "topic": "ml", "year": 2024, "language": "en", "page": 1}` |
| GET | `/api/search/suggest?q=mach` | Автодоповнення |
| GET | `/api/shows/{id}` | Деталі подкасту |
| GET | `/api/people/{id}` | Профіль гостя/ведучого |
| GET | `/api/recommendations/by-topic/{show_id}?limit=5` | Рекомендації по темі |
| GET | `/api/recommendations/by-guest/{episode_id}?limit=5` | Рекомендації по гостю |
| GET | `/api/graph/collaborations/{person_id}?depth=2` | Граф співпраць |

---

## Як тестувати без реальних БД

```bash
# Запустити бекенд зі стабами (без Docker):
cd backend && USE_STUBS=true uvicorn app.main:app --reload --port 8000

# Тепер відкрити frontend/index.html в браузері
# або запустити простий HTTP сервер:
cd frontend && python -m http.server 3000

# API буде на http://localhost:8000/api/
# Якщо CORS — при локальній розробці бекенд вже дозволяє http://localhost:3000
```

Стаби повертають in-memory дані — UI повністю функціональний без Docker.

---

## Поради

- Використовуй `innerHTML` з шаблонними рядками для рендеру — це нормально для цього проєкту
- Highlight: ES повертає `<em>` теги, CSS `.search-hit em` вже стилізує їх жовтим фоном
- Для навігації між сторінками (епізод → гість → епізод) можна використовувати hash routing (`#episode/ep_001`, `#person/p_001`) або просто показувати/ховати секції
- `transcript` формат: `[Speaker Name]: text... [Another Speaker]: more text...` — можна парсити регулярним виразом `/\[([^\]]+)\]:/g` для розділення по спікерах
- Chapters: `start_sec` → `Math.floor(sec/60) + ":" + String(sec%60).padStart(2, "0")` для форматування часу
