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

## Polyglot Persistence — обґрунтування

### MongoDB — основне сховище документів
- **Що зберігає:** Повні документи епізодів з гетерогенною схемою
- **Чому:** Документна модель ідеальна для подкастів — кожен епізод має різний набір полів (chapters, sponsors, ratings, transcript). SQL потребував би 10+ таблиць та JOIN для одного запиту. MongoDB зберігає все в одному документі → 1 запит замість N JOIN-ів
- **Шардінг:** 3 ноди, shard key = `show_id` (hashed) — рівномірний розподіл

### Elasticsearch — повнотекстовий пошук
- **Що зберігає:** Текстові поля для пошуку (title, description, transcript)
- **Чому:** Пошук по транскрипціях (3000-8000 слів) через `LIKE %...%` в SQL неможливий під навантаженням. ES використовує інвертований індекс → пошук за мілісекунди. Додатково: highlighting, fuzzy search, facets

### Neo4j — графові зв'язки та рекомендації
- **Що зберігає:** Вузли (Person, Show, Episode) та зв'язки (HOSTS, BELONGS_TO, APPEARED_IN)
- **Чому:** Запит "знайти всі подкасти де гість X з'являвся разом з гостем Y" в SQL потребує 4-5 JOIN-ів. В Neo4j це 3-рядковий Cypher запит. Рекомендації "схожі подкасти" працюють миттєво через обхід графа

### Redis — кеш та стан
- **Що зберігає:** Кеш пошукових результатів, лічильники статистики, конфіг генератора
- **Чому:** Повторні запити (або з переставленими словами) не повинні навантажувати ES. Нормалізація запиту + кеш → відповідь за 1-2мс замість 50мс

## CQRS Flow

```
WRITE (Command):
  Generator/API → MongoDB (source of truth)
               → Elasticsearch (search index)
               → Neo4j (graph relationships)

READ (Query):
  Повнотекстовий пошук → Redis (cache) → Elasticsearch
  Документи/фільтрація → MongoDB
  Зв'язки/рекомендації → Neo4j
  Статистика            → Redis (counters)
```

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

## Bottleneck Analysis

```
  [ REDIS CACHE ]          =======>  100,000+ RPS  (Найширше)
  [ BACKEND API ]          =======>   10,000 RPS
  [ ELASTICSEARCH ]        =======>    3,000 RPS
  [ MONGODB WRITE ]        =======>    1,000 RPS
  [ GENERATOR (DATA) ]     =======>       10 RPS   (Найвужче)
```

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
