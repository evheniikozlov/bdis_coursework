# API-контракт BDIS Podcasts (v1.0)

Базовий префікс: `/api`. Усі відповіді JSON (крім SSE). Час — у мілісекундах (`*_ms`), unix-час — у секундах (`ts`).
Цей файл — **джерело правди** для фронтенду та бекенду. Нові поля можна додавати, існуючі — не перейменовувати.

**Помилки:** недоступна БД → `503 {"detail": "...", "component": "mongo|elastic|neo4j|redis"}` (ніколи не 500).
Не знайдено → `404 {"detail": "..."}`. Кожна відповідь має заголовок `X-Response-Time: <ms>`.

---

## 1. Наявні ендпоінти (не змінюються, лише доповнюються)

| Метод | Шлях | Опис |
|---|---|---|
| GET | `/health` | `{status, stubs}` |
| GET | `/episodes?topic&year&min_duration&max_duration&page&page_size` | MongoDB, `PaginatedResponse[EpisodeListItem]`; точний `total` — з ES (`count`), `partial`/`unavailable_shards` — якщо шарда недоступна |
| POST | `/episodes` | створити (Mongo → ES → Neo4j, bump епохи) → `Episode` |
| GET/PUT/DELETE | `/episodes/{id}` | картка / оновлення / видалення (propagate у ES+Neo4j) |
| GET | `/shows/{show_id}` | `ShowDetail` (Mongo) |
| GET | `/aggregations/topics`, `/aggregations/duration` | Mongo aggregate |
| POST | `/search` | `SearchRequest` (+ `sort`: `relevance`\|`newest`\|`oldest`\|`longest`\|`shortest`) → `SearchResponse`, точний `total` |
| GET | `/search/suggest?q` | `[{text, score}]` |
| GET | `/people/{person_id}?offset=0&limit=100` | `PersonDetail` (Neo4j): сторінка появ, `total_appearances`, `appearances_by_show` |
| GET | `/recommendations/by-topic/{show_id}`, `/recommendations/by-guest/{episode_id}` | Neo4j |
| GET | `/graph/search-persons?name`, `/graph/top-guests`, `/graph/shows?topic`, `/graph/common-guests?show1&show2`, `/graph/shortest-path?person1&person2`, `/graph/collaborations/{person_id}?depth` | Neo4j |
| GET | `/stats` | `SystemStats` (як раніше; `generator.running` тепер реальний) |
| POST | `/generator/speed {speed}` · GET `/generator/speed` | 10..5000 (обрізається) |
| POST | `/generator/start`, `/generator/stop`, `/generator/reset` | |
| GET | `/generator/status` | `{running, speed, total_loaded, error, offset, cycle, paused_reason, backpressure}` |
| POST | `/generator/backpressure {slo_ms}` | SLO часу запису батчу для AIMD (20…10000 мс) → стан backpressure |

### SearchResponse (розширено)
```json
{
  "hits": [{"episode_id","show_title","title","topics":[],"published","duration_sec","score","highlights":{"title":["..<em>..</em>.."],"description":[],"transcript":[]}}],
  "total": 123, "page": 1, "page_size": 20,
  "facets": {"topics": {"ml": 10}, "years": {"2024": 5}},
  "source": "redis | elastic | mongo-fallback",
  "took_ms": 0.8,
  "normalized_query": "машин навчан",
  "cache_key": "search:v12:машин навчан|ml||||1|20",
  "cache_epoch": 12,
  "degraded": false
}
```

---

## 2. Нові ендпоінти

### 2.1 Пошук — історія
`GET /search/recent?limit=50&origin=user|shadow|all` (за замовчуванням `user`)
```json
[{"query":"Машинне навчання","normalized":"машин навчан","filters":{"topic":"ml"},"total":42,
  "status":"Знайдено | Пусто | Помилка","source":"redis","took_ms":0.7,"ts":1765900000.1,"origin":"user"}]
```

### 2.2 Живі метрики (опитування раз на 1 с)
`GET /metrics/live`
```json
{
  "ts": 1765900000.0,
  "write": {
    "running": true, "target_rps": 500, "actual_rps": 498.0, "total_written": 12345,
    "per_db": {
      "mongo":   {"rps": 498.0, "batch_ms": 35.2, "errors": 0},
      "elastic": {"rps": 498.0, "batch_ms": 60.1, "errors": 0},
      "neo4j":   {"rps": 490.0, "batch_ms": 80.4, "errors": 0}
    },
    "paused_reason": null,
    "outbox": {"elastic": 0, "neo4j": 0, "needs_resync": {"elastic": false, "neo4j": false}}
  },
  "read": {
    "rps": 20.0, "p50_ms": 3.1, "p95_ms": 41.0, "p99_ms": 70.2, "errors": 0,
    "by_source": {
      "redis":   {"count": 120, "p50_ms": 0.6, "p95_ms": 1.2},
      "elastic": {"count": 30,  "p50_ms": 25.0, "p95_ms": 60.0},
      "mongo":   {"count": 40,  "p50_ms": 4.0, "p95_ms": 12.0},
      "neo4j":   {"count": 20,  "p50_ms": 8.0, "p95_ms": 30.0}
    }
  },
  "shadow": {"running": true, "target_rps": 20, "actual_rps": 19.8, "repeat_ratio": 0.2, "actual_repeat_ratio": 0.18},
  "cache": {"hits": 100, "misses": 50, "hit_rate": 0.66, "keys": 37, "epoch": 12},
  "process": {"cpu_percent": 35.0, "rss_mb": 180.0},
  "series": [
    {"ts": 1765899999, "write_rps": 500, "mongo_rps": 500, "elastic_rps": 500, "neo4j_rps": 490,
     "read_rps": 20, "p50_ms": 3.0, "p95_ms": 40.0, "cache_hit_rate": 0.6,
     "redis_p50_ms": 0.6, "elastic_p50_ms": 25.0, "mongo_p50_ms": 4.0, "neo4j_p50_ms": 8.0, "errors": 0}
  ]
}
```
`series` — останні 120 секунд, по одному елементу на секунду, від найстарішого до найновішого.

### 2.3 Тіньовий читач
`GET /shadow` → `{"running": false, "rps": 0, "repeat_ratio": 0.2, "mix": {"search":0.5,"episode":0.2,"list":0.15,"graph":0.15}}`
`POST /shadow {"rps": 20, "repeat_ratio": 0.2}` → той самий об'єкт. `rps=0` → зупинка. `rps` обрізається до 0..200, `repeat_ratio` до 0..0.2.

### 2.4 Кластер MongoDB
`GET /cluster/topology` (кешується ~1 с; не повинен падати, якщо вузли недоступні)
```json
{
  "ts": 1765900000.0,
  "servers": [
    {"name": "mongo-node-a", "up": true, "members": [
      {"rs": "shard1RS", "host": "mongo-node-a:27101", "state": "PRIMARY | SECONDARY | ARBITER | RECOVERING | STARTUP2 | DOWN | UNKNOWN",
       "health": 1, "lag_sec": 0.0, "uptime_sec": 3600, "priority": 1}
    ]}
  ],
  "replica_sets": [
    {"name": "shard1RS", "primary": "mongo-node-b:27101", "members_up": 3, "members_total": 3,
     "has_majority": true, "writable": true}
  ],
  "mongos": [{"host": "mongos-1:27017", "up": true, "ping_ms": 0.9}],
  "shards": [{"shard": "shard1RS", "docs": 16500, "size_mb": 120.5, "chunks": 12}],
  "sharded": true, "shard_key": {"show_id": "hashed"}, "balancer_running": false
}
```

`GET /health/deep`
```json
{"overall": "ok | degraded | down",
 "components": {
   "mongo":   {"up": true, "ping_ms": 1.2, "detail": "mongos-1,mongos-2"},
   "elastic": {"up": true, "ping_ms": 3.0, "detail": "green"},
   "neo4j":   {"up": true, "ping_ms": 2.0, "detail": ""},
   "redis":   {"up": true, "ping_ms": 0.4, "detail": ""}
 }}
```

### 2.5 Аналітика
`GET /analytics/mapreduce?metric=topics|duration|guests|years`
```json
{"metric": "topics",
 "map": [{"shard": "shard1RS", "host": "mongo-node-a:27101", "read_from": "SECONDARY", "docs_scanned": 16500,
          "took_ms": 40.2, "partial": {"ml": 3000, "science": 2900}}],
 "reduce": {"took_ms": 0.3, "result": {"ml": 9000, "science": 8700}},
 "total_ms": 45.0,
 "check": {"mongos_aggregate_ms": 60.0, "equal": true}}
```
Для `duration` partial/result: `{"ml": {"sum": 123, "count": 4, "avg": 30.7}}`. Для `guests`: топ-20 `{"Ім'я": count}`.

`GET /analytics/explain?kind=targeted|scatter&show_id=show_0001&year=2024`
```json
{"kind": "targeted", "query": {"show_id": "show_0001"},
 "stage": "SINGLE_SHARD | SHARD_MERGE", "shards": ["shard2RS"], "n_returned": 250,
 "docs_examined": 250, "keys_examined": 250, "took_ms": 3, "index": "show_id_1", "raw": { ... }}
```

`POST /analytics/shard-write-bench {"n": 5000, "batch": 500}`
```json
{"n": 5000,
 "single": {"collection": "bench_single", "shards": 1, "took_ms": 2100.0, "docs_per_sec": 2380.0},
 "sharded": {"collection": "bench_sharded", "shards": 3, "took_ms": 1300.0, "docs_per_sec": 3850.0},
 "speedup": 1.62, "distribution": {"shard1RS": 1650, "shard2RS": 1700, "shard3RS": 1650}}
```

### 2.6 Логи
`GET /logs?q=&level=INFO&logger=&limit=200` → `[{"ts": 1765900000.1, "level": "INFO", "logger": "app.loader", "message": "..."}]` (новіші — останні)
`GET /logs/stream?level=INFO` — **SSE**, `event: log`, `data: {ts, level, logger, message}`; heartbeat коментар кожні 15 с.
`GET /logs/level` → `{"root": "INFO", "loggers": {"app.loader": "INFO", "app.services.mongodb_service": "INFO", ...}}`
`PUT /logs/level {"level": "DEBUG", "logger": "app.loader" | null}` → той самий об'єкт.

### 2.7 Адміністрування / відновлення
`GET /admin/outbox` → `{"elastic": {"size": 0, "needs_resync": false}, "neo4j": {...}, "reconciler_running": true, "max_size": 200000}`
`POST /admin/resync/{elastic|neo4j}` → `{"status": "started"}`; `GET /admin/resync` → `{"elastic": {"running": false, "done": 0, "total": 0, "error": null}, "neo4j": {...}}`

### 2.8 Черга запису по шардах MongoDB
`GET /admin/mongo-queue` → `{"enabled": true, "map_loaded": true, "max_queue": 20000, "blocked": null | "причина паузи",
"disk_free_gb": 97.3, "shards": [{"name": "shard3RS", "state": "up|readonly|down|unknown", "breaker_open": false,
"mode": "queue|disk|redistribute", "queue": {"redis", "memory", "disk", "spill", "total"}, "overflow": false,
"rps", "queued_rps", "drained_rps", "queued_total", "drained_total", "dropped_total", "redistributed_total", "last_error"}]}`
(те саме — у `GET /metrics/live` → `write.mongo_queue`).

`POST /admin/mongo-queue/limit {limit}` — ліміт черги однієї шарди (100…1 000 000).

`POST /admin/mongo-queue/{shard}/{clear|disk|redistribute}` — рішення адміністратора при переповненні:
очистити чергу (`{"dropped": n}`), вивантажити на диск (`{"moved_to_disk": n, "path"}`), перерозподілити
на інші шарди (`{"redistribute_to": [...]}`).

### 2.9 Файли та fault injection
`GET /health/deep` → додатково `"files": {"logfile": [{"path", "ok", "error", "dropped", "reopened", "fault_injected"}]}`.
`POST /admin/fault/logfile {enabled: true|false}` — імітація відмови диска для файлу логів.

