# Mock-бекенд для UI

`mock_server.py` — сервер лише на stdlib Python (3.9+), який:

- віддає статику з `frontend/` (як nginx у Docker);
- реалізує **всі** ендпоінти з `docs/API.md` на правдоподібних даних, що змінюються в часі:
  перші 1500 епізодів з `data_generation/test_output.jsonl` (якщо файлу немає — синтетичні),
  генератор запису, тіньовий читач, кеш Redis з епохами та нормалізацією запиту,
  SSE-потік логів, рівні логерів, outbox/resync, map-reduce, explain, бенчмарк запису;
- імітує failover: кожні 70 с `mongo-node-b` «падає» на 25 с (вибори нового PRIMARY у `shard1RS`,
  пауза генератора), потім повертається (STARTUP2 → RECOVERING → SECONDARY) і за пріоритетом знову стає PRIMARY.

## Запуск

```bash
python3 frontend/dev/mock_server.py            # http://localhost:8100/
python3 frontend/dev/mock_server.py --warm     # одразу генератор 500/с + тіньовий читач 20 RPS
python3 frontend/dev/mock_server.py --no-failover --docs 3000
```

Порт за замовчуванням — **8100** (8000 зайнятий бекендом у Docker).

UI можна також направити на будь-який бекенд параметром `?api=`:
`http://localhost:8100/?api=http://localhost:8000/api#overview`
(справжній FastAPI має дозволяти CORS для цього origin).

## Керування деградацією (лише mock)

| Запит | Дія |
|---|---|
| `GET /api/_mock/toggle?c=redis` (`elastic`, `neo4j`, `mongo`) | вимкнути / увімкнути компонент → 503, банер деградації, fallback пошуку |
| `GET /api/_mock/node?n=mongo-node-c` | «зупинити» / «запустити» сервер MongoDB (аналог `docker stop bdis_mongo_node_c`) |
| `GET /api/_mock/state` | що зараз вимкнено |

Приклад репетиції сценарію «вбиваємо сервер»: відкрити вкладку **Кластер**, виконати
`curl 'localhost:8100/api/_mock/node?n=mongo-node-c'` — сервер червоніє, у хронології з'являються
події втрати більшості/виборів; повторний виклик повертає вузол.

## Перевірка без браузера

```bash
curl -s localhost:8100/api/metrics/live | python3 -m json.tool | head
curl -s -X POST localhost:8100/api/search -H 'Content-Type: application/json' -d '{"query":"машинне навчання"}' | head -c 300
curl -sN localhost:8100/api/logs/stream?level=INFO     # SSE
```

Скриншоти в headless Chrome (вкладки без SSE):

```bash
google-chrome --headless=new --disable-gpu --window-size=1600,1000 --virtual-time-budget=8000 \
  --screenshot=/tmp/ui_overview.png 'http://localhost:8100/#overview'
```

Помилки JS (окрім очікуваних 503) UI виводить у червоний блок `#js-errors` унизу сторінки.
