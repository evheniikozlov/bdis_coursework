# BDIS · Подкасти та Гості

Курсова робота з дисципліни «Бази даних та інформаційні системи» (КПІ ім. Ігоря Сікорського, ФПСМ),
варіант 10. Розподілена високонавантажена система збору, збереження, повнотекстового пошуку та
моніторингу інформації про подкасти, епізоди, ведучих і гостей.

**Polyglot persistence:**

| Сховище | Роль |
|---|---|
| **MongoDB 7** (3 шарди × 3 репліки на 4 серверах, 2 mongos) | основне сховище документів, джерело правди |
| **Elasticsearch 8** | повнотекстовий пошук по транскрипціях і описах, фасети, точні підрахунки каталогу |
| **Neo4j 5** | граф «ведучий — подкаст — епізод — гість», рекомендації |
| **Redis 7** | кеш пошуку з нормалізацією запитів, черги (outbox, черга запису по шардах), стан генератора |

Бекенд — FastAPI (asyncio), фронтенд — vanilla JS + nginx. Генератор пише 10…5000 документів/с
зі слайдера в UI, тіньовий читач створює фонове навантаження читання; дашборд показує latency,
RPS, кеш, стан кластера і черг у реальному часі.

## Запуск

Потрібно: Docker з Compose v2, ~8 ГБ вільної RAM (стенд споживає ~6 ГБ), ~10 ГБ диска, Python 3.10+
для генерації корпусу.

```bash
git clone <repo> && cd bdis_coursework
cp .env.example .env

# 1. Корпус даних (одноразово, ~5–10 хв; файл у git не зберігається)
cd data_generation
python fetch_test_articles.py                      # пул текстів для транскрипцій (Wikipedia API)
python generate_corpus.py --text-pool text_pool_test.jsonl --out corpus.jsonl
cd ..

# 2. Кластер і застосунок (перший старт ~2 хв: ініціалізація replica set-ів і шардування)
make up            # або: docker compose up -d --build
make ps            # стан контейнерів
```

- UI: http://localhost:3000
- API та Swagger: http://localhost:8000/docs

На вкладці «Огляд» оберіть швидкість генератора і натисніть **Start**. Після демонстрації
натисніть **Stop** і поставте тіньовий читач на 0 RPS.

Без Docker (in-memory заглушки замість БД, для розробки UI/API): `make dev`.

## Демонстрація відмовостійкості

| Команда | Що відбувається |
|---|---|
| `scripts/demo/shard.sh stop 3` / `start 3` | шарда повністю недоступна: дві інші пишуть з тією ж швидкістю, документи третьої — у її черзі (UI → Кластер), після повернення дозаписуються |
| `scripts/demo/kill_server.sh b [--hard]` / `restore_server.sh b` | падіння «сервера» MongoDB: вибори PRIMARY, більшість 2/3 зберігається |
| `docker stop bdis_redis` | кеш вимкнено, черги — у пам'яті процесу, пошук працює без кешу |
| `docker stop bdis_elasticsearch` | пошук через MongoDB fallback, записи для ES — в outbox |
| `docker stop bdis_neo4j` | граф/рекомендації — 503, решта працює, записи — в outbox |
| `docker stop bdis_backend` | graceful shutdown ≤ 6 с: батч дописано, offset збережено |
| `curl -X POST localhost:8000/api/admin/fault/logfile -H 'content-type: application/json' -d '{"enabled":true}'` | відмова файлу логів: система працює, логи — у stdout і UI |

## Тести

```bash
make install                # залежності у .venv
make test                   # 225 тестів на заглушках (без Docker)
make test-real              # інтеграційні тести на живому кластері
```

## Документація

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — архітектура, шари, потоки даних, топологія кластера
- [docs/API.md](docs/API.md) — ендпоінти
- [docs/MIGRATIONS.md](docs/MIGRATIONS.md) — міграції схеми MongoDB
- [PROJECT_INFO.md](PROJECT_INFO.md) — опис системи: рішення, виміри, оптимізації
- [report/](report/) — пояснювальна записка (docx, pdf) і її збірка

## Автори

Козлов Євгеній (MongoDB), Васильєв Михайло (Neo4j), Гарбарчук Назар (Elasticsearch),
Зубрій Богдан (Redis, UI) — група КМ-41.
