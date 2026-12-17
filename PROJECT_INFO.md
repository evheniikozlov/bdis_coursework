# БДІС Курсова — Інфо про проєкт та FAQ до захисту

> Див. також: `docs/ARCHITECTURE.md` (архітектура), звіт `report/Звіт_БДІС_курсова.docx`.

## Зміст
1. [Загальний опис](#1-загальний-опис)
2. [Архітектура](#2-архітектура)
3. [Чому саме ці БД (обґрунтування вибору)](#3-чому-саме-ці-бд)
4. [MongoDB — основне сховище](#4-mongodb--основне-сховище)
5. [Elasticsearch — повнотекстовий пошук](#5-elasticsearch--повнотекстовий-пошук)
6. [Neo4j — графова БД](#6-neo4j--графова-бд)
7. [Redis — кешування](#7-redis--кешування)
8. [Генератор даних та завантаження](#8-генератор-даних-та-завантаження)
9. [Веб-інтерфейс](#9-веб-інтерфейс)
10. [Docker-інфраструктура](#10-docker-інфраструктура)
11. [Тести](#11-тести)
12. [FAQ — типові питання на захисті](#12-faq--типові-питання-на-захисті)

---

## 1. Загальний опис

**Тема (варіант 10):** Подкасти та Гості — розподілена високонавантажена система збору, збереження, повнотекстового пошуку та моніторингу інформації.

**Сутності:** Подкасти (Shows), Епізоди (Episodes), Ведучі (Hosts), Запрошені гості (Guests).

**Стек:** FastAPI (Python) + MongoDB (шардований) + Elasticsearch + Neo4j + Redis + Nginx.

**Команда:**
| Хто | Відповідальність |
|-----|-----------------|
| Женя | MongoDB, загальна архітектура, генератор даних, Redis — кешування |
| Міша | Neo4j — граф зв'язків, рекомендації, складні запити |
| Назар | Elasticsearch — повнотекстовий пошук, підказки |
| Богдан | UI |

---

## 2. Архітектура

```
┌─────────────────────────────────────────────────────────┐
│                   Nginx (порт 3000)                     │
│              Статика + проксі /api → backend            │
└──────────────────────┬──────────────────────────────────┘
                       │
┌──────────────────────▼──────────────────────────────────┐
│               FastAPI Backend (порт 8000)                │
│                                                          │
│   /api/episodes    → MongoDB    (CRUD, фільтри, агрегації) │
│   /api/search      → Redis     → Elasticsearch           │
│   /api/graph/*     → Neo4j     (граф, рекомендації)      │
│   /api/stats       → Всі 4 БД  (моніторинг)            │
│   /api/generator   → DataLoader (завантаження даних)     │
└──┬──────────┬──────────┬──────────┬──────────────────────┘
   │          │          │          │
   ▼          ▼          ▼          ▼
MongoDB    Elastic    Neo4j      Redis
(шардінг    Search    (граф       (кеш
 3 ноди)              зв'язків)   запитів)
```

**Принцип — Polyglot Persistence:** кожна БД використовується для того, в чому вона найкраща. Дані дублюються частково: MongoDB зберігає повний документ, ES — тільки текстові поля для пошуку, Neo4j — тільки зв'язки (Person, Episode, Show).

---

## 3. Чому саме ці БД

| БД | Для чого | Чому не інша |
|----|----------|-------------|
| **MongoDB** | Основне сховище: повний документ епізоду, CRUD, фільтрація, пагінація, агрегації | Гнучка схема (документи з різними полями), горизонтальне масштабування через шардінг, нативна підтримка масивів (topics, guest_ids) |
| **Elasticsearch** | Повнотекстовий пошук по title, description, transcript з релевантністю, підсвіткою, фасетами | Inverted index + BM25 scoring — те, для чого ES створений. MongoDB text index не дає scoring, highlighting, faceted aggregation |
| **Neo4j** | Зв'язки: хто де виступав, спільні гості між шоу, найкоротший шлях між людьми, рекомендації | Графові запити (shortest path, BFS, 4-рівневі traversals) на реляційній БД потребують купу JOIN-ів; Neo4j робить це нативно через index-free adjacency |
| **Redis** | Кеш пошукових запитів, лічильники статистики, конфігурація генератора | In-memory key-value з TTL, O(1) операції, ідеальний для кешу та лічильників |

---

## 4. MongoDB — основне сховище

### Шардований кластер (4 сервери, кільце 3×3)

```
Client → mongos-1 (:27017), mongos-2 (:27027)       ← два маршрутизатори в URI
  shard1RS: mongo-node-a, b, d   :27101  (бажаний PRIMARY b)
  shard2RS: mongo-node-a, b, c   :27102  (бажаний PRIMARY c)
  shard3RS: mongo-node-a, c, d   :27103  (бажаний PRIMARY d)
  configRS: mongo-node-b, c, d   :27019  — метадані шардінгу
```

- **3 шарди × 3 репліки** на 4 «серверах» (контейнерах): кожен сервер тримає 3 процеси mongod різних
  наборів, тож втрата будь-якого одного сервера забирає лише по одному члену кожного набору — більшість
  (2/3) лишається всюди.
- `electionTimeoutMillis: 5000`; запис `w:majority, j:true`, `retryWrites`; читання `primaryPreferred`,
  аналітика — `secondaryPreferred`.
- **Config server** (теж набір із 3 членів) зберігає метадані: які чанки де лежать.
- **mongos** — stateless router, приймає запити і маршрутизує на потрібний шард.

### Shard key

```javascript
sh.enableSharding("podcasts");
sh.shardCollection("podcasts.episodes", { show_id: "hashed" });
```

**Shard key: `show_id`** з **hashed** стратегією.

**Чому `show_id`?**
- Епізоди одного шоу логічно пов'язані — запити типу "всі епізоди шоу X" часто виконуються разом.
- Значень show_id достатньо (200 шоу) для рівномірного розподілу по 3 шардах.

**Чому hashed, а не ranged?**
- **Ranged** — документи з близькими значеннями ключа потрапляють на один шард. Якщо одне шоу генерує 90% контенту — один шард перевантажений (hotspot).
- **Hashed** — MongoDB хешує show_id перед розподілом. Навіть якщо show_id послідовні ("show_001", "show_002"), вони рівномірно розкидаються по всіх шардах. Це усуває hotspots.

**Компроміс hashed:** scatter-gather на range-запитах (напр. "всі шоу з show_id від A до B"), бо діапазон хешується в різні чанки. Але для нашого use case це не проблема — ми не робимо range-запитів по show_id.

**Як працює маршрутизація:**
```
Запит: find({"show_id": "show_042"})
  1. mongos хешує "show_042" → отримує hash value
  2. Дивиться в config server: цей hash → chunk X → shard2RS
  3. Відправляє запит тільки на shard2 (targeted query)

Запит: find({"year": 2024})
  1. Запит не містить shard key
  2. mongos відправляє на ВСІ 3 шарди (scatter)
  3. Збирає результати (gather)
```

### Колекція та індекси

**Колекція:** `podcasts.episodes`

**Індекси:**
```
episode_id  (unique) — швидкий пошук за ID
show_id              — фільтрація по шоу
topics               — фільтрація по темі (масив)
year                 — фільтрація по року
duration_sec         — фільтрація по тривалості
published            — сортування за датою
```

### Основні запити

| Операція | Метод | Запит |
|----------|-------|-------|
| Створити | `insert_one(doc)` | Вставка повного документа |
| Отримати | `find_one({"episode_id": id})` | Пошук за унікальним ID |
| Список з фільтрами | `find(query).sort("published", -1).skip().limit()` | topic ∈ topics, year =, duration_sec range |
| Bulk insert | `insert_many(docs, ordered=False)` | ordered=False — продовжує при дублікатах |
| Кількість по темах | `aggregate([$unwind "$topics", $group {_id: "$topics", count: {$sum: 1}}])` | Розгортає масив topics і групує |
| Середня тривалість | `aggregate([$unwind, $group {avg: {$avg: "$duration_sec"}}])` | Аналогічно з $avg |

### Чому ordered=False у bulk insert?

При `ordered=True` MongoDB зупиняється на першому дублікаті. При `ordered=False` — пропускає дублікати і вставляє решту. Це важливо при перезапуску генератора: частина даних вже є, і ми не хочемо втрачати новий батч через одну повторну вставку.

---

## 5. Elasticsearch — повнотекстовий пошук

### Індекс та маппінг

**Індекс:** `podcasts_episodes`

```json
{
  "episode_id": "keyword",        // точний match, не аналізується
  "show_id": "keyword",
  "show_title": "text",           // standard analyzer (токенізація, lowercase)
  "title": "text",
  "description": "text",
  "transcript": "text",
  "guest_names": "text",
  "topics": "keyword",            // точний match для фільтрів та агрегацій
  "year": "integer",
  "duration_sec": "integer",
  "published": "date"
}
```

**Налаштування:** `number_of_replicas: 0` — single-node кластер, репліки нікуди розміщувати.

### Пошуковий запит

```json
{
  "query": {
    "bool": {
      "must": [{
        "multi_match": {
          "query": "machine learning",
          "fields": ["title^3", "description^2", "transcript", "show_title", "guest_names"],
          "fuzziness": "AUTO"
        }
      }],
      "filter": [
        {"term": {"topics": "ML"}},
        {"range": {"duration_sec": {"gte": 600, "lte": 3600}}}
      ]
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
  }
}
```

**Що тут відбувається:**

1. **multi_match** — шукає по 5 полях одночасно:
   - `title^3` — збіг у заголовку важить втричі більше
   - `description^2` — опис вдвічі важливіший за транскрипцію
   - `fuzziness: "AUTO"` — толерантність до помилок (edit distance 1-2 залежно від довжини слова)

2. **bool.filter** — фільтри НЕ впливають на scoring (на відміну від must), але швидші бо кешуються.

3. **highlight** — ES повертає фрагменти тексту де знайдено збіг, обгорнуті в `<em>`.

4. **aggs (агрегації)** — одночасно з пошуком рахує кількість документів по кожній темі та року. Це дає фасети: "ML (45), Science (23), History (12)".

### Autocomplete (suggest)

```json
{"query": {"prefix": {"title": {"value": "mach"}}}, "size": 5}
```

Знаходить документи де `title` починається з "mach" → ["Machine Learning Basics", "Machines of the Future", ...].

### Watermark-пороги (важливий нюанс)

ES блокує запис коли диск заповнений:
- **low (90%)** — не розміщує нові шарди
- **high (95%)** — переносить шарди (в single-node — стають unassigned)
- **flood_stage (97%)** — індекс стає read-only

Ми піднімаємо ці пороги при старті, бо працюємо на одній машині.

---

## 6. Neo4j — графова БД

### Модель графа

```
(Person) -[:HOSTS]-> (Show)
(Person) -[:APPEARED_IN]-> (Episode)
(Episode) -[:BELONGS_TO]-> (Show)
```

**Вузли:**
- `Person` — person_id, name
- `Show` — show_id, show_title, topics[]
- `Episode` — episode_id, title, published, duration_sec

**Зв'язки:**
- `HOSTS` — ведучий веде подкаст
- `APPEARED_IN` — гість виступив у епізоді
- `BELONGS_TO` — епізод належить подкасту

### Cypher-запити (від простих до складних)

#### 1. Пошук гостей (2 рівні: Person → Episode → Show)
```cypher
MATCH (p:Person)
WHERE toLower(p.name) CONTAINS toLower($name)
OPTIONAL MATCH (p)-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(s:Show)
WITH p, count(DISTINCT e) AS episodes, count(DISTINCT s) AS shows
RETURN p.person_id, p.name, episodes, shows
ORDER BY episodes DESC LIMIT $limit
```

#### 2. Топ гостей за різноманітністю шоу (3 рівні: Person → Episode → Show)
```cypher
MATCH (p:Person)-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(s:Show)
WITH p, count(DISTINCT s) AS shows_count,
     count(DISTINCT e) AS episodes_count,
     collect(DISTINCT s.show_title)[..5] AS show_names
WHERE shows_count > 1
RETURN p.person_id, p.name, shows_count, episodes_count, show_names
ORDER BY shows_count DESC, episodes_count DESC LIMIT $limit
```

**Навіщо:** знаходить гостей, що виступали в найбільшій кількості *різних* шоу. Це неможливо ефективно зробити в SQL без кількох JOIN-ів.

#### 3. Спільні гості між двома шоу (4 рівні: Show ← Episode ← Person → Episode → Show)
```cypher
MATCH (:Show {show_id: $show_id_1})<-[:BELONGS_TO]-(e1:Episode)<-[:APPEARED_IN]-(g:Person)
WHERE $show_id_1 <> $show_id_2
WITH g, count(DISTINCT e1) AS c1, collect(e1)[..50] AS es1
WITH collect(g) AS guests1, collect([g, c1, es1]) AS side1
MATCH (:Show {show_id: $show_id_2})<-[:BELONGS_TO]-(e2:Episode)<-[:APPEARED_IN]-(g:Person)
WHERE g IN guests1
WITH side1, g, count(DISTINCT e2) AS c2, collect(e2)[..50] AS es2
WITH g, es2, [x IN side1 WHERE x[0] = g][0] AS s1, c2
WITH g, s1[1] + c2 AS total_appearances, s1[2] AS es1, es2
CALL (es1) { UNWIND es1 AS e RETURN collect(DISTINCT e.title)[..5] AS show1_episodes }
CALL (es2) { UNWIND es2 AS e RETURN collect(DISTINCT e.title)[..5] AS show2_episodes }
RETURN g.person_id AS person_id, g.name AS name,
       show1_episodes, show2_episodes, total_appearances
ORDER BY total_appearances DESC
```

Гості кожного шоу збираються окремо і перетинаються (`WHERE g IN guests1`): обхід «від гостя» розгортав би всі його тисячі появ (супервузол). Назви епізодів — лише з перших 50 епізодів гостя.

**Чому це важливо:** 4 рівні зв'язків (`Show←Episode←Person→Episode→Show`). В SQL це 4 JOIN-и. В Neo4j — один pattern match, що виконується ефективно завдяки index-free adjacency (кожен вузол зберігає прямі вказівники на сусідів).

#### 4. Найкоротший шлях між двома гостями
```cypher
MATCH (p1:Person {person_id: $pid1}), (p2:Person {person_id: $pid2}),
      path = shortestPath((p1)-[:APPEARED_IN|BELONGS_TO*]-(p2))
RETURN [n IN nodes(path) |
  CASE
    WHEN n:Person THEN {type: 'person', id: n.person_id, label: n.name}
    WHEN n:Episode THEN {type: 'episode', id: n.episode_id, label: n.title}
    WHEN n:Show THEN {type: 'show', id: n.show_id, label: n.show_title}
  END
] AS path_nodes, length(path) AS path_length
```

**Як працює shortestPath:** BFS від p1 до p2 через зв'язки APPEARED_IN та BELONGS_TO. Результат — ланцюг: `Person → Episode → Show ← Episode ← Person`. Алгоритмічна складність O(V+E), на відміну від рекурсивних CTE в SQL.

#### 5. Рекомендації по темі (подібні шоу)
```cypher
MATCH (s1:Show {show_id: $show_id}), (s2:Show)
WHERE s2 <> s1
WITH s2, [t IN s2.topics WHERE t IN s1.topics] AS common
WHERE size(common) > 0
RETURN s2.show_id, s2.show_title, common, size(common) AS score
ORDER BY score DESC LIMIT $limit
```

#### 6. Рекомендації по гостю (епізоди з тим самим гостем)
```cypher
MATCH (e1:Episode {episode_id: $episode_id})<-[:APPEARED_IN]-(g:Person)
CALL (g, e1) {
    MATCH (g)-[:APPEARED_IN]->(e2:Episode)
    WHERE e2 <> e1
    WITH e2 LIMIT $fanout
    RETURN e2
}
WITH e2, collect(DISTINCT g.name) AS shared_guests
WITH e2, shared_guests, size(shared_guests) AS score, e2.published AS published
ORDER BY score DESC, published DESC
LIMIT $limit
MATCH (e2)-[:BELONGS_TO]->(s:Show)
RETURN e2.episode_id AS episode_id,
       e2.title      AS title,
       s.show_title  AS show_title,
       published,
       shared_guests[0]    AS guest_name,
       shared_guests,
       score
ORDER BY score DESC, published DESC
```
`$fanout` = 200 появ на гостя (див. «Супервузли»).

### Супервузли (supernodes) і як ми з ними впорались

У даних ~800 людей на мільйони епізодів (корпус проходиться циклічно з новими id), тож кожна людина має
тисячі `APPEARED_IN` (на 2 млн — ~2,5 тис., на 8 млн — ~25 тис.). Будь-який обхід «від людини» читає їх усі.

| Запит | Було | Рішення | Стало |
|---|---|---|---|
| Мережа співпраці, глибина 2 | 2,5 с | перші 100 зв'язків кожного вузла (`COLLAB_FANOUT`) | ~130 мс, 90–97 % тих самих вузлів |
| Картка людини | 320–450 КБ, усі появи; на 8 млн сортування 1,5–3 с | `COUNT {}` зі сховища ступенів + сторінка 100 у порядку ланцюжка (нещодавно додані), `?offset&limit`, «Показати ще» в UI | 15 КБ, 1–40 мс |
| Спільні гості | до 1,3 с | гості кожного шоу окремо + перетин | ~40 мс, результат ідентичний |
| «Той самий гість» на 8 млн | 1,5–5,3 с | 200 появ на гостя (`RECOMMEND_FANOUT`) | 2–94 мс |

### Constraints (унікальність)
```cypher
CREATE CONSTRAINT person_id_unique FOR (p:Person) REQUIRE p.person_id IS UNIQUE
CREATE CONSTRAINT show_id_unique FOR (s:Show) REQUIRE s.show_id IS UNIQUE
CREATE CONSTRAINT episode_id_unique FOR (e:Episode) REQUIRE e.episode_id IS UNIQUE
```

### MERGE замість CREATE

При завантаженні даних використовуємо `MERGE` а не `CREATE`:
```cypher
MERGE (p:Person {person_id: row.person_id})
SET p.name = CASE WHEN row.name <> '' THEN row.name ELSE coalesce(p.name, '') END
```

**MERGE** = "знайди або створи". Якщо вузол вже існує — оновлює SET. Якщо ні — створює. Це забезпечує ідемпотентність: можна перезапустити генератор і не створити дублікати.

---

## 7. Redis — кешування

### Схема ключів

```
search:v{epoch}:{norm}|topic|year|min|max|page|size → JSON-результат пошуку (TTL 60 с)
cache:epoch                → номер «покоління» кешу (INCR = інвалідація всього пошукового кешу)
graph:top_guests:{limit}   → агрегат «топ гостей» з Neo4j (свіже 30 с, stale до 5 хв, не залежить від епохи)
agg:* / analytics:*        → агрегації та map-reduce MongoDB (той самий SWR-кеш + single-flight)
graph:shows:{topic}:{limit}→ список шоу зі статистикою (TTL 30 с)
recent:queries             → список останніх запитів (LPUSH + LTRIM) для UI
stat:total_queries, stat:cache_hits, stat:cache_misses → лічильники
loader:offset, loader:cycle→ позиція генератора у файлі (продовження після рестарту)
outbox:{elastic|neo4j}     → id записів, які не вдалося записати у вторинну БД
outbox:needs_resync        → прапорець «outbox переповнено → потрібна повна перебудова»
shadow:config              → налаштування тіньового читача
```

### Нормалізація запитів (`backend/app/core/text.py`)

lower-case → прибрати пунктуацію → токени → стоп-слова → легкий стемінг (англ./укр.) →
**сортування** → дедуплікація.

**Приклад:** `"Machine Learning"`, `"learning machines"`, `"MACHINE, Learning!"` → `learn machin` —
один ключ кешу, тож другий і третій запити — HIT.

### Як працює кешування пошуку

```
1. Запит: "machine learning", topic=ml, page=1
2. norm = "learn machin"; epoch = GET cache:epoch (напр. 418)
3. key  = search:v418:learn machin|ml||||1|20
4. GET key ── HIT  → відповідь з Redis (на сервері ~0,25 мс), source=redis
           └─ MISS → Elasticsearch (10–30 мс) → SETEX key 60 → source=elastic
5. Elasticsearch недоступний → fallback на текстовий індекс MongoDB (source=mongo-fallback, degraded=true);
   деградований результат НЕ кешується.
```

### Інвалідація: епоха замість видалення ключів

- Генератор після запису робить `INCR cache:epoch` **не частіше ніж раз на 5 с** (rate-limit), CRUD —
  одразу. Старі ключі не видаляються: вони просто стають недосяжними і зникають за TTL.
- Сценарій «пишемо 500 док/с 30 секунд»: епоха змінюється ~7 разів, перший запит після кожної зміни —
  MISS, решта — HIT (виміряно: див. `report/data/cache_refresh_500.csv`, звіт розділ 5.7).
- Тобто результати пошуку відстають від записаних даних максимум на ~5 с (+ refresh_interval ES 2 с).

### Захист від cache stampede (граф)

Важкі агрегації Neo4j (`top_guests`, `list_shows`) кешуються на 30 с і виконуються **single-flight**:
при промаху в Neo4j іде лише один запит на ключ, решта паралельних чекають його результат. Без цього під
навантаженням десятки одночасних агрегацій вичерпували пам'ять транзакцій Neo4j
(`MemoryPoolOutOfMemoryError`). Тимчасова перевантаженість Neo4j повертається клієнту як 503, не 500.

---

## 8. Генератор даних та завантаження

### Як генеруються дані

**Файл:** `data_generation/generate_corpus.py` — 50 000 епізодів, 200 шоу, 800 людей, 5 тем (ml, science,
history, startups, cinema), англомовні транскрипції з фрагментів Wikipedia. Результат — `corpus.jsonl`
(~820 МБ).

### Як працює завантаження (`backend/app/loader/`)

- **Швидкість 10…5000 док/с** (слайдер у UI, змінюється на льоту). 4 батчі на секунду: батч = швидкість / 4,
  максимум 500 (10 → 2, 500 → 125, 5000 → 500).
- **Конвеєр:** MongoDB (w:majority, j:true) → потім паралельно Elasticsearch і Neo4j; наступний батч
  починає читатися, поки попередній ще пишеться у вторинні БД.
- **Запис по шардах** (`loader/shard_writer.py`): бекенд рахує, на яку шарду піде кожен документ (той самий
  hashed-ключ, що в MongoDB, + `config.chunks`), і пише групу кожної шарди окремо (таймаут 5 с). Документи
  недоступної шарди — у її чергу (Redis `mongoq:<shard>` → пам'ять процесу → диск), дві інші шарди пишуть з
  тією ж швидкістю. Після повернення — FIFO-дозапис, потім індексація в ES/Neo4j. Виміряно: shard1/shard2
  101/86 док/с до і 100/84 під час відключення shard3; черга 3 740 → дозапис за 4,5 с; втрат 0.
- **Переповнення черги** (ліміт 20 000) → ERROR «сповіщення адміністратору», банер у UI, генератор на паузі;
  дії: очистити / вивантажити на диск / перерозподілити між живими шардами (бази `podcasts_spill_<shard>`).
- **Backpressure (AIMD):** медіана часу циклу батчу > SLO (600 мс) → швидкість ×0,7, інакше +5 %/с до цілі;
  розмір батчу йде за дозволеною швидкістю. В UI — стан і поле SLO.
- **MongoDB недоступна** без маршрутизації (стаби, стара карта) → батч повторюється з експоненційним backoff
  і jitter (`delay/2 + U(0, delay/2)`); дублікати відкидає унікальний індекс `{show_id, episode_id}`. Якщо
  MongoDB недоступна > 60 с, генератор зупиняється з ERROR, але offset збережено — після старту продовжить
  з того ж місця, нічого не втрачено.
- **Graceful shutdown:** SIGTERM → ≤ 5 с на поточні запити → тіньовий читач, генератор (дописує батч,
  зберігає offset), черги шард (пам'ять → диск), reconciler, клієнти БД. Виміряно 5,8 с.
- **ES / Neo4j недоступні** → id батчу йдуть в outbox (Redis, ліміт 200 000), reconciler кожні 2 с
  дописує їх після відновлення. Переповнення → прапорець `needs_resync` → `POST /api/admin/resync/{db}`.
- **Нескінченний режим:** після кінця файлу генератор починає нове коло з суфіксом `_g{n}` в id і «легкою»
  транскрипцією (≤1 КБ) — даних вистачає на будь-яку тривалість тесту.
- **Offset** зберігається в Redis (`loader:offset`, `loader:cycle`) — рестарт бекенду не дублює і не
  пропускає записи.
- Кожні 5 с з'являється не більше одного `INCR cache:epoch` (див. розділ 7).

### UI-контроль генератора (вкладка «Огляд»)

- Слайдер швидкості, Start/Stop, лічильники записаного в кожну БД, час батчу кожної БД, розмір outbox,
  графіки в реальному часі (оновлення раз на секунду).
- Тіньовий читач (0–200 RPS, ≤20 % повторів) — створює реалістичне навантаження на читання під час
  запису.

---

## 9. Веб-інтерфейс

### Секції UI

| Секція | Що робить | Яку БД використовує |
|--------|-----------|-------------------|
| **Генератор** | Слайдер швидкості, Start/Stop/Reset, статус | Redis (швидкість), всі БД (reset) |
| **Статистика** | 8 плиток з лічильниками в реальному часі | Всі 4 БД |
| **Пошук/Епізоди** | Єдина секція: текст → ES, без тексту → MongoDB | MongoDB + Elasticsearch |
| **Гості** | Пошук, top гостей, shortest path | Neo4j |
| **Шоу** | Список шоу, спільні гості між шоу | Neo4j |
| **Модальне вікно** | Деталі епізоду або гостя | MongoDB + Neo4j |

### Як працює пошук (єдина секція)

```
Користувач вводить текст?
├── ТАК → POST /api/search (Elasticsearch)
│         Результат: hits з scoring, highlighting (<em>), facets (topics/years)
│
└── НІ  → GET /api/episodes (MongoDB)
          Результат: список з фільтрами (topic, year, duration), пагінація
```

**Фільтри** (topic, year, duration) працюють в обох режимах: в ES вони йдуть як `bool.filter`, в MongoDB як query параметри.

**Пагінація:** prev/next, показує `page / totalPages`. В ES: `from` + `size`. В MongoDB: `skip` + `limit`.

### Статистика в реальному часі

`updateStats()` запускається кожну 1 секунду:
1. Запит `GET /api/stats` → отримує лічильники з усіх БД
2. Оновлює UI: MongoDB count, ES count, Neo4j nodes, cache hits, hit rate
3. Якщо кількість записів змінилась — автоматично оновлює список епізодів

### Графові запити в UI

**Гості:**
- Поле пошуку → таблиця з іменем, кількістю епізодів та шоу
- Top guests — найрізноманітніші гості (3 рівні)
- Shortest path — ввести два person_id → ланцюг зв'язків з іконками (👤 🎙 📻)

**Шоу:**
- Таблиця з фільтром по темі → show_title, topics, episode_count, guest_count
- Common guests — ввести два show_id → таблиця спільних гостей (4 рівні)

---

## 10. Docker-інфраструктура

### Всі сервіси (12 контейнерів)

```
bdis_mongo_node_a..d     — 4 «сервери» MongoDB: у кожному 3 mongod (члени різних шард / configRS)
bdis_mongos_1, _2        — два маршрутизатори mongos (порти 27017, 27018), драйвер перемикається між ними
bdis_mongo_init          — одноразова ідемпотентна ініціалізація: replica set-и, addShard, шардування колекції
bdis_elasticsearch       — ES single-node (порт 9200)
bdis_neo4j               — Neo4j (порти 7474, 7687)
bdis_redis               — Redis з AOF persistence (порт 6379)
bdis_backend             — FastAPI + uvicorn (порт 8000), graceful shutdown ≤ 5 с, stop_grace_period 30 с
bdis_frontend            — Nginx (порт 3000)
```

### Мережа

Всі контейнери в одній bridge-мережі `bdis_net`. Звертаються один до одного по hostname (напр. `mongodb://mongos:27017`, `http://elasticsearch:9200`).

### Перезапуск і пам'ять

- Усі довгоживучі сервіси — `restart: unless-stopped`: якщо ядро вб'є контейнер (OOM) або процес впаде,
  Docker підніме його сам. Ручні `docker stop` / `docker kill` (демонстрація відмов) Docker вважає свідомою
  зупинкою і **не** перезапускає (перевірено) — тому `scripts/demo/kill_server.sh` працює як раніше.
- Вузол MongoDB: 3 mongod під лімітом 2 ГБ, кеш WiredTiger 0,25 ГБ на процес,
  `tcmallocAggressiveMemoryDecommit=1` (звільнена пам'ять одразу повертається ОС — без цього node-a
  отримав OOM-kill на 2,2 млн документів).
- Elasticsearch (купа 768 МБ, ліміт 2,5 ГБ) і Neo4j (купа 512 МБ, page cache 384 МБ, ліміт 1792 МБ) —
  `memswap_limit = mem_limit`: JVM без swap (купа в swap = кожен GC читає з диска). Neo4j додатково має
  `db.memory.transaction.total.max=384m`: важкий запит отримує помилку (→ 503), а не вбиває контейнер.

### Init-контейнери MongoDB

Контейнер `mongo-init` з `restart: "no"` чекає, поки всі 4 сервери стануть healthy, ініціалізує replica
set-и (configRS, shard1RS…shard3RS, з пріоритетами бажаних PRIMARY), додає шарди через mongos і шардує
колекцію `episodes` за `{show_id: "hashed"}`. Скрипт ідемпотентний: повторний запуск
(`docker compose run --rm mongo-init`) нічого не ламає.

### Volumes

Кожна БД має свій том для persistence: `mongo_node_a_data`…`mongo_node_d_data`, `es_data`, `neo4j_data`,
`redis_data`. Каталог `./spool` (bind mount) — черги шард, вивантажені на диск. Дані зберігаються між перезапусками контейнерів.

---

## 11. Тести

### Що тестується

| Файл | БД | Що перевіряється |
|------|----|-|
| `test_mongodb.py` | MongoDB | CRUD, bulk insert, фільтри (topic, year, duration), пагінація, агрегації (count_by_topic, avg_duration), деталі шоу |
| `test_elasticsearch.py` | Elasticsearch | Індексація, пошук (позитивний/негативний), highlighting (`<em>`), фасети (topics, years), autocomplete |
| `test_neo4j.py` | Neo4j | build_graph_rows (unit), upsert (ідемпотентність), person detail, guest appearances, рекомендації (by topic, by guest), collaboration graph |
| `test_redis.py` | Redis | Нормалізація запитів, кеш get/set, TTL expiry, invalidation по патерну, статистика (hits/misses/hit_rate), generator speed |
| `test_api.py` | Stubs | Health check, CRUD через API, search, stats, generator control, агрегації |
| `test_sharding.py` | MongoDB | запис проходить через ключ шардування, кількість у шардах = записаному, w:majority |
| `test_shard_writer.py` | Stubs | хеш = MongoDB, недоступна шарда не гальмує інші, черга, FIFO-дозапис, переповнення і 3 дії адміністратора, Redis → пам'ять → диск, читання без шарди, AIMD |
| `test_search_filters.py` | Stubs | фільтри тривалості змінюють total і сторінки, сортування, сортування в ключі кешу |
| `test_loader.py` | Stubs | генератор без втрат при збоях MongoDB, outbox, швидкість, нескінченний режим |
| `test_cache.py`, `test_normalize.py` | Stubs | ключі кешу, епоха, HIT/MISS, стемінг |
| `test_ops.py`, `test_logging.py` | Stubs | 503 замість 500, метрики, тіньовий читач, рівні логування, SSE, стійкий файл логів |
| `test_odm.py`, `test_migrations.py` | Stubs / MongoDB | ODM, міграції схеми, копіювання з чекпоінтом |

Разом: 15 модулів, **225 passed, 2 skipped** на заглушках (`make test`, ~1,5 хв) + інтеграційні на живому кластері.

### Stubs (заглушки)

Для запуску тестів без Docker є in-memory реалізації всіх сервісів (`backend/app/services/stubs.py`). Вони реалізують ті ж інтерфейси (`MongoServiceBase`, `ElasticServiceBase` тощо), але зберігають дані в `dict`.

Вмикаються через `USE_STUBS=true` в `.env`.

---

## 12. FAQ — типові питання на захисті

### Архітектура та обґрунтування

**Q: Чому polyglot persistence, а не одна БД?**

Кожна задача потребує свого типу БД:
- Повнотекстовий пошук з релевантністю → ES (inverted index, BM25)
- Графові зв'язки та обхід → Neo4j (index-free adjacency)
- Гнучке зберігання документів + шардінг → MongoDB
- Кешування з TTL → Redis

Одна реляційна БД потребувала б: повнотекстових розширень (pg_trgm/tsvector — гірше за ES), рекурсивних CTE для графів (повільніше за Neo4j), ручного шардінгу.

**Q: Як дані синхронізуються між БД?**

Усі три БД отримують дані з одного батчу одночасно через `asyncio.gather()`. Немає eventual consistency між БД — вони отримують однакові дані в рамках одного батчу. Якщо одна БД впала — інші продовжують (кожна операція в `try/except` з таймаутом).

**Q: Що буде якщо одна з БД впаде?**

Система продовжує працювати в degraded mode:
- Endpoint `/api/stats` обертає кожну БД в `try/except` — повертає 0 замість помилки
- DataLoader обертає кожну bulk-операцію в `_safe_call` з таймаутом — пропускає батч для цієї БД
- Пошук без ES: користувач може переключитися на MongoDB-browse (без тексту в пошуку)

---

### MongoDB

**Q: Навіщо шардінг? Як він працює?**

Шардінг — горизонтальне масштабування: дані розподіляються між кількома серверами. У нас 3 шарди. `mongos` router приймає запити і маршрутизує: scatter-gather (якщо запит не містить shard key) або targeted (якщо містить). Config server зберігає метадані — які чанки на якому шарді.

**Q: Який shard key і чому?**

Shard key — `show_id` з **hashed** стратегією: `sh.shardCollection("podcasts.episodes", { show_id: "hashed" })`.

Чому `show_id`: епізоди одного шоу логічно пов'язані, запити "всі епізоди шоу X" — частий use case. Значень достатньо (200 шоу) для рівномірного розподілу.

Чому **hashed** а не ranged: hashed рівномірно розкидає дані по шардах (хешує show_id перед розподілом), що усуває hotspots. Ranged міг би покласти всі епізоди популярного шоу на один шард.

Компроміс: запити без shard key (напр. `find({"year": 2024})`) виконуються як scatter-gather — mongos відправляє на всі 3 шарди і збирає результати. Запити з shard key (`find({"show_id": "show_042"})`) — targeted, йдуть на один шард.

**Q: Чому `ordered=False` в bulk insert?**

Якщо `ordered=True`, перший дублікат зупинить всю вставку. При `ordered=False` MongoDB пропускає дублікати і вставляє решту. Це критично при перезапуску генератора — частина даних вже є.

**Q: Як працюють агрегації?**

Pipeline з двох стадій:
1. `$unwind "$topics"` — розгортає масив: один документ з `topics: ["ML", "Science"]` стає двома
2. `$group {_id: "$topics", count: {$sum: 1}}` — групує і рахує

---

### Elasticsearch

**Q: Як працює scoring (релевантність)?**

ES використовує BM25 (розвиток TF-IDF):
- **TF** — частота терміну в документі (більше входжень = більший score)
- **IDF** — зворотна частота в корпусі (рідкісні слова важливіші)
- **Boosting:** `title^3` означає що збіг у заголовку важить втричі більше за збіг у transcript

**Q: Що таке fuzziness: AUTO?**

Толерантність до помилок (edit distance):
- Слово 1-2 символи: точний збіг
- 3-5 символів: 1 помилка дозволена
- 6+ символів: 2 помилки

Наприклад: "machin lerning" → знайде "machine learning".

**Q: Що таке фасети?**

Агрегації, що виконуються одночасно з пошуком. Запит "machine learning" повертає не тільки результати, а й: `topics: {ML: 45, Science: 23}`, `years: {2024: 30, 2023: 15}`. Це дає UI фільтри з кількістю результатів.

**Q: Чим bool.filter відрізняється від bool.must?**

`must` впливає на scoring (документ з більшою кількістю збігів отримує вищий score). `filter` НЕ впливає на scoring і кешується ES — це швидше для точних фільтрів (topic, year, duration range).

**Q: Що таке highlighting?**

ES повертає фрагменти тексту із збігами обгорнутими в `<em>`: `"...це нова <em>модель</em> для <em>машинного навчання</em>..."`. UI показує ці фрагменти з жовтим фоном.

---

### Neo4j

**Q: Що таке index-free adjacency?**

Кожен вузол у Neo4j зберігає прямі вказівники (pointer) на своїх сусідів. Щоб знайти сусідів — не потрібен index lookup (як у SQL JOIN). Це робить обхід графу O(кількість зв'язків вузла), а не O(розмір таблиці).

**Q: Чому MERGE а не CREATE?**

`MERGE` = "знайди або створи". Забезпечує ідемпотентність: при повторному завантаженні тих самих даних не створюються дублікати. `CREATE` завжди створює новий вузол.

**Q: Як працює shortestPath?**

BFS (breadth-first search) від одного вузла до іншого через зв'язки APPEARED_IN та BELONGS_TO. Складність O(V+E). Результат: ланцюг вузлів, наприклад: `Person A → Episode X → Show Y ← Episode Z ← Person B`. Це означає що A і B обидва виступали в шоу Y (але в різних епізодах).

**Q: Що таке 4-рівневий запит?**

Кількість "стрибків" по зв'язках. `Common guests`: `Show1 ← Episode1 ← Person → Episode2 → Show2` — 4 стрибки. В SQL це 4 JOIN-и з проміжними таблицями. В Cypher — один MATCH pattern.

**Q: Навіщо `collect(DISTINCT ...)[..5]`?**

`collect()` збирає значення в масив. `DISTINCT` — унікальні. `[..5]` — перші 5 (щоб не повертати 1000 елементів). Це pattern comprehension — фішка Cypher.

---

### Redis

**Q: Навіщо нормалізація запитів?**

Без нормалізації: `"Python Podcast"` і `"podcast python"` — два різні кеш-ключі. З нормалізацією обидва стають `"podcast python"` → один кеш-запис. Це збільшує cache hit rate.

**Q: Який TTL і чому?**

60 секунд для пошуку, 30 с для агрегатів графа. Актуальність забезпечує не TTL, а **епоха**: під час
запису `cache:epoch` інкрементується не частіше ніж раз на 5 с, і всі старі ключі стають недосяжними.
TTL лише прибирає «осиротілі» ключі з пам'яті. Компроміс:
- занадто короткий TTL → низький hit rate без запису, ES навантажений;
- занадто довгий → більше пам'яті під непотрібні ключі старих епох (на актуальність не впливає).

**Q: Як рахується hit rate?**

`hit_rate = cache_hits / total_queries`. Показує який відсоток запитів обслужив кеш без звернення до ES.

---

### Генератор та завантаження

**Q: Чому паралельне завантаження, а не послідовне?**

Послідовно: MongoDB (100мс) → ES (200мс) → Neo4j (150мс) = 450мс на батч.
Паралельно: `asyncio.gather(mongo, es, neo4j)` = max(100, 200, 150) = 200мс на батч.
Вдвічі швидше. Плюс якщо одна БД зависла на 30с — інші вже завершили і не чекають.

**Q: Що таке rate limiting в генераторі?**

Якщо користувач встановив speed=10 (записів/сек), а батч із 10 записів оброблений за 0.1с — генератор "спить" 0.9с перед наступним батчем. Це контролює навантаження на БД.

**Q: Як адаптивний batch size працює?**

Генератор робить 4 батчі на секунду: `batch = clamp(speed / 4, 1, 500)` (10 → 2, 500 → 125, 5000 → 500).
Так навіть на малій швидкості дані з'являються щочверть секунди, а на великій — не більше 500 документів в
одному bulk (менше fsync на документ, ніж 10 дрібних батчів/с).

---

### Продуктивність

**Q: Як забезпечується latency < 100мс?**

1. **Redis кеш** — повторні запити повертаються за <1мс
2. **ES індекси** — пошук по inverted index, не full scan
3. **MongoDB індекси** — 6 індексів покривають всі типи фільтрів
4. **Neo4j constraints** — uniqueness constraints створюють індекси автоматично
5. **Паралельний запис** — не блокує read-операції

**Q: Як забезпечується 10+ RPS?**

1. Async-архітектура: FastAPI + asyncio — один процес обслуговує багато запитів без блокування
2. Redis кеш: повторні запити не доходять до ES
3. Connection pooling: всі драйвери (motor, elasticsearch[async], neo4j) тримають пул з'єднань

---

### Інфраструктура

**Q: Чому Docker Compose?**

Одна команда `docker compose up` піднімає 10+ сервісів з правильною конфігурацією, мережею та volumes. Без Docker довелося б встановлювати кожну БД окремо, налаштовувати мережу тощо.

**Q: Як Nginx використовується?**

Два завдання:
1. Роздає статичні файли (HTML/CSS/JS) на порті 3000
2. Проксює `/api/*` запити на backend (порт 8000)

Це дозволяє фронтенду і бекенду бути на одному домені (без CORS-проблем у production).

**Q: Що таке init-контейнери?**

Контейнери з `restart: "no"` — запускаються один раз, виконують setup (ініціалізація replica sets, додавання шардів) і зупиняються. Використовуються для одноразових операцій при розгортанні.
