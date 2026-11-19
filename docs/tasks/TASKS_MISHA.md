# Таски — Міша (Neo4j)
# Таски — Міша (Neo4j)
# Таски — Міша (Neo4j)
# Таски — Міша (Neo4j)

## Гілка: `feature/neo4j`

---

## Швидкий старт

```bash
# 1. Клонувати та перейти на гілку
git clone git@github.com:evheniikozlov/bdis_coursework.git
cd bdis_coursework
git checkout feature/neo4j

# 2. Python 3.12+, створити venv
python -m venv .venv && source .venv/bin/activate

# 3. Встановити залежності
pip install -r requirements.txt

# 4. Скопіювати .env
cp .env.example .env
# Для локальної розробки змінити:
#   NEO4J_URI=bolt://localhost:7687
#   NEO4J_USERNAME=neo4j
#   NEO4J_PASSWORD=password
#   USE_STUBS=false

# 5. Запустити бекенд зі стабами (без Docker, для перевірки)
cd backend && USE_STUBS=true uvicorn app.main:app --reload --port 8000

# 6. Або підняти Neo4j в Docker
docker compose up -d neo4j
# Зачекати ~15 сек, потім перевірити:
curl http://localhost:7474   # має відкритись Neo4j Browser
# Bolt endpoint: bolt://localhost:7687

# 7. Запустити тести
cd backend && python -m pytest tests/test_neo4j.py -v
```

---

## Інтерфейс (що реалізувати)

Повні сигнатури — у файлі `backend/app/services/base.py` → клас `Neo4jServiceBase`.
Приклад реалізації (стаби) — у `backend/app/services/stubs.py` → клас `Neo4jServiceStub`.

---

## Правила мерджу

**Можна змінювати:**
- `backend/app/services/neo4j_service.py`
- `backend/tests/test_neo4j.py`

**НЕ чіпати:**
- `backend/app/models/*`, `backend/app/services/base.py`, `backend/app/routers/*`
- `backend/app/dependencies.py`, `backend/app/main.py`, `docker-compose.yml`

Якщо потрібна зміна в моделях або base.py — повідомити тімліду.

---

## Змінні оточення

| Змінна | Приклад | У коді |
|--------|---------|--------|
| `NEO4J_URI` | `bolt://neo4j:7687` (Docker) або `bolt://localhost:7687` (локально) | `settings.neo4j_uri` |
| `NEO4J_USERNAME` | `neo4j` | `settings.neo4j_username` |
| `NEO4J_PASSWORD` | `password` | `settings.neo4j_password` |
| `USE_STUBS` | `false` | `settings.use_stubs` |

---

## Приклад даних (що завантажувати в граф)

Кожен епізод — JSON з такими полями (для побудови графу):

```json
{
  "episode_id": "ep_0000002",
  "show_id": "show_0000",
  "show_title": "The Bold Tech Podcast",
  "title": "transformers: A Deep Dive",
  "topics": ["ml"],
  "host_ids": ["p_00033"],
  "guest_ids": ["p_00004"],
  "guest_names": ["Alex Thompson"],
  "published": "2023-11-04",
  "duration_sec": 2362
}
```

**Поля для вузлів:**
- `Person`: `person_id` (з host_ids/guest_ids), `name` (з guest_names)
- `Show`: `show_id`, `show_title`, `topics[]`
- `Episode`: `episode_id`, `title`, `published`, `duration_sec`

**Зв'язки:**
- `(Person)-[:HOSTS]->(Show)` — ведучий веде подкаст
- `(Episode)-[:BELONGS_TO]->(Show)` — епізод належить подкасту
- `(Person)-[:APPEARED_IN]->(Episode)` — гість виступив у епізоді

---

## Файл: `backend/app/services/neo4j_service.py`
## Тести: `backend/tests/test_neo4j.py`
## Пакет: `neo4j==5.25.0`

### Клас `Neo4jService(Neo4jServiceBase)`

### Методи та типи повернення

| Метод | Return Type | Опис |
|-------|-------------|------|
| `startup()` | `None` | Підключення, створення constraints |
| `shutdown()` | `None` | Закрити драйвер (`await self.driver.close()`) |
| `upsert_episode_graph(dict)` | `None` | Завантажити 1 епізод у граф (MERGE nodes + relationships) |
| `bulk_upsert_graph(list[dict])` | `int` | Batch завантаження через UNWIND, повернути кількість |
| `get_person_detail(str)` | `PersonDetail \| None` | Профіль людини: hosted shows + guest appearances |
| `get_guest_appearances(str)` | `list[dict]` | Всі епізоди де гість з'являвся |
| `recommend_by_topic(str, int)` | `list[dict]` | Подкасти зі спільними темами |
| `recommend_by_guest(str, int)` | `list[dict]` | Інші епізоди з тим самим гостем |
| `collaboration_graph(str, int)` | `dict` | Граф співпраць гостей |
| `total_nodes()` | `dict[str, int]` | Кількість вузлів по типах |

### Pydantic модель (з `app.models.person`)

```python
class Person(BaseModel):
    person_id: str
    name: str

class PersonDetail(Person):
    hosted_shows: list[dict] = []      # [{"show_id": "...", "show_title": "..."}]
    guest_appearances: list[dict] = [] # [{"episode_id": "...", "title": "...", "show_title": "...", "published": "..."}]
    total_appearances: int = 0
```

---

## Завдання

### 1. startup() — підключення та constraints

```python
from neo4j import AsyncGraphDatabase
from app.config import settings

self.driver = AsyncGraphDatabase.driver(
    settings.neo4j_uri,
    auth=(settings.neo4j_username, settings.neo4j_password),
)

# Створити constraints (unique)
async with self.driver.session() as session:
    await session.run("CREATE CONSTRAINT IF NOT EXISTS FOR (p:Person) REQUIRE p.person_id IS UNIQUE")
    await session.run("CREATE CONSTRAINT IF NOT EXISTS FOR (s:Show) REQUIRE s.show_id IS UNIQUE")
    await session.run("CREATE CONSTRAINT IF NOT EXISTS FOR (e:Episode) REQUIRE e.episode_id IS UNIQUE")
```

### 2. shutdown()

```python
await self.driver.close()
```

### 3. upsert_episode_graph — MERGE nodes + relationships

Для кожного епізоду створити/оновити вузли та зв'язки:

```python
async def upsert_episode_graph(self, episode: dict) -> None:
    async with self.driver.session() as session:
        # Show node
        await session.run(
            "MERGE (s:Show {show_id: $show_id}) "
            "SET s.show_title = $show_title, s.topics = $topics",
            show_id=episode["show_id"],
            show_title=episode.get("show_title", ""),
            topics=episode.get("topics", []),
        )

        # Episode node + BELONGS_TO
        await session.run(
            "MERGE (e:Episode {episode_id: $episode_id}) "
            "SET e.title = $title, e.published = $published, e.duration_sec = $duration_sec "
            "WITH e "
            "MATCH (s:Show {show_id: $show_id}) "
            "MERGE (e)-[:BELONGS_TO]->(s)",
            episode_id=episode["episode_id"],
            title=episode.get("title", ""),
            published=episode.get("published", ""),
            duration_sec=episode.get("duration_sec", 0),
            show_id=episode["show_id"],
        )

        # Hosts
        for host_id in episode.get("host_ids", []):
            await session.run(
                "MERGE (h:Person {person_id: $person_id}) "
                "WITH h "
                "MATCH (s:Show {show_id: $show_id}) "
                "MERGE (h)-[:HOSTS]->(s)",
                person_id=host_id,
                show_id=episode["show_id"],
            )

        # Guests
        for i, guest_id in enumerate(episode.get("guest_ids", [])):
            names = episode.get("guest_names", [])
            name = names[i] if i < len(names) else ""
            await session.run(
                "MERGE (g:Person {person_id: $person_id}) "
                "SET g.name = $name "
                "WITH g "
                "MATCH (e:Episode {episode_id: $episode_id}) "
                "MERGE (g)-[:APPEARED_IN]->(e)",
                person_id=guest_id,
                name=name,
                episode_id=episode["episode_id"],
            )
```

### 4. bulk_upsert_graph — batch через UNWIND

Для продуктивності використовувати `UNWIND` замість одиничних запитів:

```python
async def bulk_upsert_graph(self, episodes: list[dict]) -> int:
    async with self.driver.session() as session:
        # Batch upsert shows
        shows = [
            {"show_id": ep["show_id"], "show_title": ep.get("show_title", ""), "topics": ep.get("topics", [])}
            for ep in episodes
        ]
        await session.run(
            "UNWIND $shows AS s "
            "MERGE (show:Show {show_id: s.show_id}) "
            "SET show.show_title = s.show_title, show.topics = s.topics",
            shows=shows,
        )

        # Batch upsert episodes + BELONGS_TO
        eps = [
            {"episode_id": ep["episode_id"], "title": ep.get("title", ""),
             "published": ep.get("published", ""), "duration_sec": ep.get("duration_sec", 0),
             "show_id": ep["show_id"]}
            for ep in episodes
        ]
        await session.run(
            "UNWIND $eps AS e "
            "MERGE (ep:Episode {episode_id: e.episode_id}) "
            "SET ep.title = e.title, ep.published = e.published, ep.duration_sec = e.duration_sec "
            "WITH ep, e "
            "MATCH (s:Show {show_id: e.show_id}) "
            "MERGE (ep)-[:BELONGS_TO]->(s)",
            eps=eps,
        )

        # Batch upsert hosts + HOSTS
        hosts = []
        for ep in episodes:
            for hid in ep.get("host_ids", []):
                hosts.append({"person_id": hid, "show_id": ep["show_id"]})
        if hosts:
            await session.run(
                "UNWIND $hosts AS h "
                "MERGE (p:Person {person_id: h.person_id}) "
                "WITH p, h "
                "MATCH (s:Show {show_id: h.show_id}) "
                "MERGE (p)-[:HOSTS]->(s)",
                hosts=hosts,
            )

        # Batch upsert guests + APPEARED_IN
        guests = []
        for ep in episodes:
            names = ep.get("guest_names", [])
            for i, gid in enumerate(ep.get("guest_ids", [])):
                guests.append({
                    "person_id": gid,
                    "name": names[i] if i < len(names) else "",
                    "episode_id": ep["episode_id"],
                })
        if guests:
            await session.run(
                "UNWIND $guests AS g "
                "MERGE (p:Person {person_id: g.person_id}) "
                "SET p.name = g.name "
                "WITH p, g "
                "MATCH (e:Episode {episode_id: g.episode_id}) "
                "MERGE (p)-[:APPEARED_IN]->(e)",
                guests=guests,
            )

    return len(episodes)
```

### 5. get_person_detail — профіль людини

```python
async def get_person_detail(self, person_id: str) -> PersonDetail | None:
    async with self.driver.session() as session:
        result = await session.run(
            "MATCH (p:Person {person_id: $pid}) "
            "OPTIONAL MATCH (p)-[:HOSTS]->(s:Show) "
            "OPTIONAL MATCH (p)-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(es:Show) "
            "RETURN p.person_id AS person_id, p.name AS name, "
            "collect(DISTINCT {show_id: s.show_id, show_title: s.show_title}) AS hosted_shows, "
            "collect(DISTINCT {episode_id: e.episode_id, title: e.title, show_title: es.show_title, published: e.published}) AS appearances",
            pid=person_id,
        )
        record = await result.single()
        if not record or record["person_id"] is None:
            return None

        # Фільтруємо None записи (від OPTIONAL MATCH)
        hosted = [s for s in record["hosted_shows"] if s.get("show_id") is not None]
        appearances = [a for a in record["appearances"] if a.get("episode_id") is not None]

        return PersonDetail(
            person_id=record["person_id"],
            name=record["name"] or "",
            hosted_shows=hosted,
            guest_appearances=appearances,
            total_appearances=len(appearances),
        )
```

### 6. get_guest_appearances — всі появи гостя

```python
async def get_guest_appearances(self, person_id: str) -> list[dict]:
    async with self.driver.session() as session:
        result = await session.run(
            "MATCH (p:Person {person_id: $pid})-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(s:Show) "
            "RETURN e.episode_id AS episode_id, e.title AS title, "
            "s.show_id AS show_id, s.show_title AS show_title, e.published AS published "
            "ORDER BY e.published DESC",
            pid=person_id,
        )
        return [dict(record) async for record in result]
```

### 7. recommend_by_topic — подкасти зі спільними темами

```python
async def recommend_by_topic(self, show_id: str, limit: int = 5) -> list[dict]:
    async with self.driver.session() as session:
        result = await session.run(
            "MATCH (s1:Show {show_id: $show_id}) "
            "MATCH (s2:Show) WHERE s2 <> s1 "
            "WITH s1, s2, [t IN s1.topics WHERE t IN s2.topics] AS common "
            "WHERE size(common) > 0 "
            "RETURN s2.show_id AS show_id, s2.show_title AS show_title, common "
            "ORDER BY size(common) DESC LIMIT $limit",
            show_id=show_id,
            limit=limit,
        )
        return [dict(record) async for record in result]
```

### 8. recommend_by_guest — інші епізоди з тим самим гостем

```python
async def recommend_by_guest(self, episode_id: str, limit: int = 5) -> list[dict]:
    async with self.driver.session() as session:
        result = await session.run(
            "MATCH (e1:Episode {episode_id: $eid})<-[:APPEARED_IN]-(g:Person)-[:APPEARED_IN]->(e2:Episode) "
            "WHERE e1 <> e2 "
            "MATCH (e2)-[:BELONGS_TO]->(s:Show) "
            "RETURN e2.episode_id AS episode_id, e2.title AS title, "
            "s.show_title AS show_title, g.name AS guest_name "
            "LIMIT $limit",
            eid=episode_id,
            limit=limit,
        )
        return [dict(record) async for record in result]
```

### 9. collaboration_graph — граф співпраць

```python
async def collaboration_graph(self, person_id: str, depth: int = 2) -> dict:
    async with self.driver.session() as session:
        result = await session.run(
            "MATCH (p:Person {person_id: $pid})-[:APPEARED_IN]->(e:Episode)<-[:APPEARED_IN]-(other:Person) "
            "WHERE p <> other "
            "RETURN other.person_id AS person_id, other.name AS name, count(e) AS shared_episodes "
            "ORDER BY shared_episodes DESC",
            pid=person_id,
        )
        collaborators = [dict(record) async for record in result]
        return {
            "center": person_id,
            "nodes": collaborators,
            "edges": [{"from": person_id, "to": c["person_id"], "weight": c["shared_episodes"]} for c in collaborators],
        }
```

### 10. total_nodes — кількість вузлів

```python
async def total_nodes(self) -> dict[str, int]:
    async with self.driver.session() as session:
        persons = await session.run("MATCH (p:Person) RETURN count(p) AS c")
        episodes = await session.run("MATCH (e:Episode) RETURN count(e) AS c")
        shows = await session.run("MATCH (s:Show) RETURN count(s) AS c")

        p = await persons.single()
        e = await episodes.single()
        s = await shows.single()

        return {
            "persons": p["c"] if p else 0,
            "episodes": e["c"] if e else 0,
            "shows": s["c"] if s else 0,
        }
```

---

## Тести (`test_neo4j.py`)

```python
# Використовувати окрему Neo4j базу або очищати дані перед/після тестів

# Фікстура: підключення до Neo4j
import pytest
from app.services.neo4j_service import Neo4jService

@pytest.fixture
async def neo4j_service():
    service = Neo4jService()
    await service.startup()
    yield service
    # Cleanup: видалити всі вузли та зв'язки
    async with service.driver.session() as session:
        await session.run("MATCH (n) DETACH DELETE n")
    await service.shutdown()

# Тестові дані
SAMPLE_EPISODE = {
    "episode_id": "ep_test_001",
    "show_id": "show_test_001",
    "show_title": "Test Podcast",
    "title": "Test Episode",
    "topics": ["ml", "science"],
    "host_ids": ["p_host_001"],
    "guest_ids": ["p_guest_001", "p_guest_002"],
    "guest_names": ["Alice Test", "Bob Test"],
    "published": "2024-01-15",
    "duration_sec": 1800,
}

# Тест створення графу:
# - upsert_episode_graph(SAMPLE_EPISODE)
# - Перевірити: Episode, Show, Person nodes exist
# - Перевірити: BELONGS_TO, HOSTS, APPEARED_IN relationships exist

# Тест bulk_upsert_graph:
# - bulk_upsert_graph([episode1, episode2]) → returns 2
# - total_nodes() → episodes >= 2

# Тест get_person_detail:
# - Вставити епізод, потім get_person_detail("p_guest_001")
# - Перевірити: name == "Alice Test", guest_appearances contains episode

# Тест get_guest_appearances:
# - Вставити 2 епізоди з одним гостем
# - get_guest_appearances → len >= 2

# Тест recommend_by_topic:
# - Вставити 2 шоу з перетином тем
# - recommend_by_topic(show_id) → results contain other show

# Тест recommend_by_guest:
# - Вставити 2 епізоди з одним гостем
# - recommend_by_guest(episode_id) → results contain other episode

# Тест негативний:
# - get_person_detail("nonexistent_id") → None

# Тест total_nodes:
# - Вставити дані → total_nodes() → persons > 0, episodes > 0, shows > 0
```

---

## API Endpoints (роутери, що використовують Neo4j)

| Метод | Шлях | Що повертає |
|-------|------|-------------|
| GET | `/api/people/{id}` | `PersonDetail` — профіль + всі появи |
| GET | `/api/recommendations/by-topic/{show_id}?limit=5` | `list[dict]` — подкасти зі спільними темами |
| GET | `/api/recommendations/by-guest/{episode_id}?limit=5` | `list[dict]` — епізоди з тим самим гостем |
| GET | `/api/graph/collaborations/{person_id}?depth=2` | `dict` — граф співпраць |
| GET | `/api/stats` | `SystemStats` (включає `neo4j_nodes`) |

---

## Корисні команди

```bash
# Перевірити що Neo4j працює
curl http://localhost:7474

# Відкрити Neo4j Browser
# Відкрити в браузері: http://localhost:7474
# Логін: neo4j / password

# Cypher запити в Neo4j Browser або через cypher-shell:
docker exec -it bdis_neo4j cypher-shell -u neo4j -p password

# Кількість вузлів
MATCH (n) RETURN labels(n), count(n);

# Всі зв'язки
MATCH ()-[r]->() RETURN type(r), count(r);

# Всі появи гостя
MATCH (p:Person {name: "Alice Test"})-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(s:Show)
RETURN s.show_title, e.title, e.published ORDER BY e.published DESC;

# Гості що з'являються разом
MATCH (p1:Person)-[:APPEARED_IN]->(e:Episode)<-[:APPEARED_IN]-(p2:Person)
WHERE p1 <> p2
RETURN p1.name, p2.name, count(e) AS together ORDER BY together DESC LIMIT 10;

# Shortest path між двома людьми
MATCH path = shortestPath((p1:Person {person_id: "p_00001"})-[*]-(p2:Person {person_id: "p_00002"}))
RETURN path;

# Видалити всі дані (для тестів)
MATCH (n) DETACH DELETE n;
```
