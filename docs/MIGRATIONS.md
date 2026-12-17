# ODM і міграції (задачі 16 і 17)

## 1. ODM — `backend/app/core/odm.py` (задача 17)

ORM для документної БД зветься **ODM** (Object-Document Mapper). Ми написали власний
невеликий ODM (~200 рядків) поверх Pydantic v2 + motor.

**Патерн — Data Mapper, а не Active Record.** В Active Record (Django ORM, Beanie) модель
сама себе зберігає (`episode.save()`), тобто модель знає про з'єднання з БД. У Data Mapper
модель — це лише опис даних і мапінгу, а читає й пише окремий `Repository`. Так модель
можна серіалізувати й тестувати без БД, а репозиторій у тестах легко замінити фейком.

| Елемент | Що робить |
|---|---|
| `Document` | базова pydantic-модель; метадані мапінгу на рівні класу (`ClassVar`): `__collection__`, `__id_fields__` (натуральний ключ), `__shard_key__`, `__schema_version__` |
| `to_mongo()` / `from_mongo()` | модель ↔ документ; `from_mongo` прибирає `_id`, застосовує upcaster-и, валідує |
| `key_filter()` | фільтр за натуральним ключем, **завжди з ключем шардування** `show_id`, тому mongos шле запит на одну шарду (targeted), а не на всі. Якщо оголосити модель, у натуральному ключі якої немає shard key, буде `TypeError` |
| `projection(EpisodeListItem)` | Mongo-проєкція з полів моделі списку: списки не тягнуть `transcript` |
| `@Model.upcaster(from_version=N)` | **лінива міграція схеми під час читання**: документ має `_schema_v`; старі документи доводяться до поточної версії в пам'яті, тож переписувати колекцію одразу не потрібно |
| `Repository[T]` | `get(**key)`, `find(filter, projection_model=, sort=, skip=, limit=)`, `insert_many(ordered=False)` (ідемпотентний: дублікати E11000 пропускає), `upsert`, `delete`, `count` |

`EpisodeDocument(Episode, Document)` — мапінг колекції `episodes`: поля успадковано з
`app.models.episode.Episode`, натуральний ключ `(show_id, episode_id)`, схема **v2**.
Приклад upcaster-а v1→v2: у v1 не було поля `year`, тож його виводимо з `published[:4]`.

**Чому не Beanie / ODMantic.** Нам потрібні були дві речі, яких ці бібліотеки «з коробки»
не дають або ховають від розробника. По-перше, контроль над тим, щоб кожен
точковий запит містив ключ шардування. По-друге, лінивий upcasting за версією схеми.
Крім того, у курсовій важливо показати й зрозуміти саму механіку мапінгу.
Beanie також тягне Active Record і власний життєвий цикл ініціалізації, а `MongoService`
уже написаний на motor. ODM використовують інструменти міграції (нижче). `MongoService`
поки що працює з motor напряму, а переведення його на `Repository` — окремий наступний крок.

## 2. Міграції схеми (задача 16)

`backend/app/migrations/` — раннер у стилі Alembic/Flyway для MongoDB:

* модулі `mNNNN_<назва>.py` з `async def up(db)` / `async def down(db)` знаходяться
  автоматично;
* журнал застосованих версій зберігається в колекції `_migrations`:
  `{_id: версія, name, applied_at, duration_ms}`;
* `up` застосовує лише відсутні версії за зростанням (повторний запуск нічого не робить),
  `down` відкочує у зворотному порядку, `--dry-run` лише показує план;
* `ensure_index` ідемпотентний: індекс із тією самою назвою й ключем пропускається.
  Конфлікт `IndexOptionsConflict (85)` / `IndexKeySpecsConflict (86)` логується як
  попередження, а та сама назва з іншим ключем дає явну `MigrationError`.

| Версія | Що робить |
|---|---|
| 0001 `base_indexes` | `show_id_hashed`, `show_id_1_episode_id_1` (unique), `episode_id_1`, `show_id_1`, `topics_1`, `year_1`, `duration_sec_1`, `published_1` |
| 0002 `compound_filter_sort` | `topics_1_published_-1`, `year_1_published_-1` (фільтр + сортування без SORT у пам'яті) |
| 0003 `text_title` | видаляє legacy `text_title_description` (~180 МБ) і створює `text_title` {title×3, show_title×1}, `english` |
| 0004 `esr_duration` | ESR-індекси каталогу (Equality → Sort → Range): `topics_1_published_-1_duration_sec_1`, `year_1_published_-1_duration_sec_1`, `published_-1_duration_sec_1`; видаляє замінені `topics_1_published_-1`, `year_1_published_-1`, `published_1` (кількість індексів та сама) |

Навіщо 0004: на 1,5 млн документів фільтр «тема + тривалість + рік» займав до 3,9 с — діапазон
тривалості перевірявся вже після читання документа (~16 КБ) з диска. З `duration_sec` у кінці
індексу невідповідні ключі відкидаються ще в IXSCAN: «тема + тривалість» 74–452 → 11–64 мс,
«тривалість + рік» 74–1013 → 12–38 мс. Нові індекси будуються ДО видалення старих, тож каталог
ні на мить не лишається без індексу.

На наявній БД (індекси вже створив `MongoService.ensure_schema`) міграції 0001–0003 нічого не
змінюють, лише записують журнал. Реальний запуск на кластері з 1,5 млн документів (ESR-індекси
перед цим уже побудовано вручну за 13 с під час експерименту — тож 0004 лише видаляє замінені):

```bash
.venv/bin/python scripts/migrate.py schema status --uri mongodb://localhost:27017 --db podcasts
.venv/bin/python scripts/migrate.py schema up --db podcasts --dry-run
.venv/bin/python scripts/migrate.py schema up --db podcasts            # [--to 2] [--shard]
.venv/bin/python scripts/migrate.py schema down --db podcasts --to 1   # відкотити 0004, 0003, 0002
```

```
$ python scripts/migrate.py schema up --db podcasts
→ up 0001_base_indexes — …
  індекс episodes.topics_1 вже існує з тим самим ключем — пропуск
  …
→ up 0004_esr_duration — ESR-індекси каталогу: duration_sec у кінці складених індексів (Equality → Sort → Range).
  індекс episodes.topics_1_published_-1_duration_sec_1 вже існує з тим самим ключем — пропуск
  індекс episodes.year_1_published_-1_duration_sec_1 вже існує з тим самим ключем — пропуск
  індекс episodes.published_-1_duration_sec_1 вже існує з тим самим ключем — пропуск
  видалено індекс episodes.topics_1_published_-1
  видалено індекс episodes.year_1_published_-1
  видалено індекс episodes.published_1
✓ 0004_esr_duration застосовано за 14.9 мс

$ python scripts/migrate.py schema status --db podcasts
База: mongodb://localhost:27017 / podcasts
версія  назва                       стан        застосовано                 мс
0001    base_indexes                applied     2026-12-17 05:16:53          5
0002    compound_filter_sort        applied     2026-12-17 05:16:53          2
0003    text_title                  applied     2026-12-17 05:16:53          2
0004    esr_duration                applied     2026-12-17 05:16:53         15
Поточна версія схеми: 0004
```
(час у журналі — UTC.)

## 3. Міграція даних на інший сервер або в іншу БД

```bash
# інша база на тому самому кластері (з перевіркою)
.venv/bin/python scripts/migrate.py copy \
  --src-uri mongodb://localhost:27017 --src-db podcasts \
  --dst-uri mongodb://localhost:27017 --dst-db podcasts_copy --verify

# інший сервер/кластер (ціль — mongos: одразу шардувати по {show_id: "hashed"})
.venv/bin/python scripts/migrate.py copy --src-db podcasts \
  --dst-uri mongodb://new-host:27017 --dst-db podcasts --shard --batch 1000 --verify

# перервали (Ctrl+C / збій мережі)? Продовжити з чекпоінта:
.venv/bin/python scripts/migrate.py copy ... --resume --verify
```

Порядок роботи `copy`:
1. на цілі виконуються `schema up` (і `--shard`), щоб індекси та унікальний ключ з'явилися ДО даних;
2. джерело читається курсором, відсортованим за `_id`, батчами `--batch`;
3. кожен документ проходить через `EpisodeDocument` (валідація + upcasting v1→v2) і
   пишеться `insert_many(ordered=False)`; дублікати ігноруються, тому копіювання
   ідемпотентне;
4. після кожного батча останній `_id` записується в `.migrate_checkpoint.json` (атомарно,
   пароль у URI замасковано). `--resume` продовжує з цього місця, а повторний
   `--resume` після завершення дозаливає лише нові документи (інкрементальна синхронізація);
5. `--verify` перевіряє, що кількість у джерелі (до чекпоінта) дорівнює кількості в цілі,
   і порівнює 100 випадкових документів (`$sample`) за SHA-256 канонічного JSON (без `_id`,
   порядок полів не важливий). Якщо є розбіжності, код виходу 2.

Реальний запуск (джерело — кластер з 1,5 млн документів; копіювання частинами, щоб показати чекпоінт):

```
$ python scripts/migrate.py copy --src-db podcasts --dst-db podcasts_copy --limit 3000 --verify
copy: прочитано=3000 вставлено=3000 дублікатів=0 невалідних=0 за 2.49 с (1207.2 док/с); усього за всі запуски=3000, чекпоінт=…/ckpt.json
verify: src=3000 dst=3000 кількість=OK; вибірка 100: відсутні=0, розбіжні=0 → OK

$ python scripts/migrate.py copy … --limit 2000 --resume --verify
Продовження з _id > 6b23543d00b882c026d8c6fc (раніше скопійовано 3000)
copy: прочитано=2000 вставлено=2000 дублікатів=0 невалідних=0 за 1.74 с (1148.7 док/с); усього за всі запуски=5000
verify: src=5000 dst=5000 кількість=OK; вибірка 100: відсутні=0, розбіжні=0 → OK

$ python scripts/migrate.py export --db podcasts --out dump.jsonl.gz --limit 1000
export: записано 1000 док у dump.jsonl.gz (невалідних 0), схема v2
$ python scripts/migrate.py import --db podcasts_import --in dump.jsonl.gz
import: прочитано=1000 вставлено=1000 дублікатів=0 невалідних=0
$ python scripts/migrate.py import --db podcasts_import --in dump.jsonl.gz      # повторно
Схема актуальна — нових міграцій немає
import: прочитано=1000 вставлено=0 дублікатів=1000 невалідних=0
```

Щоб не навантажувати primary джерела, у `--src-uri` можна додати `?readPreference=secondaryPreferred`.

**Через файл** (наприклад, на машину без мережевого доступу до кластера):

```bash
.venv/bin/python scripts/migrate.py export --db podcasts --out dump.jsonl.gz [--limit 1000]
.venv/bin/python scripts/migrate.py import --uri mongodb://other:27017 --db podcasts --in dump.jsonl.gz [--shard]
```

Експорт пише канонічний вигляд ODM (без `_id`, з `_schema_v`). Імпорт перед записом
застосовує міграції схеми й upcaster-и, тож повторний імпорт того самого файлу нічого не змінює.

## 4. Міграція на БД іншого типу (Elasticsearch, Neo4j)

MongoDB — джерело істини, а ES і Neo4j — похідні проєкції. Щоб перенести їх на новий сервер
(або відновити після втрати), не треба копіювати їхні дані:

1. підняти порожній ES/Neo4j і вказати `ELASTIC_URL` / `NEO4J_URI`;
2. `POST /api/admin/resync/elastic` (або `/neo4j`) запускає `Reconciler.start_resync`: outbox
   очищається, усі документи читаються з `mongo.iter_all()` батчами по 500 й ідемпотентно
   записуються в цільову БД;
3. прогрес можна дивитися через `GET /api/admin/resync` → `{running, done, total, error, started_at, finished_at}`.

## 5. Тести

* `backend/tests/test_odm.py` — мапінг, upcasting, проєкції, `key_filter`, `Repository` на in-memory фейку motor.
* `backend/tests/test_migrations.py` — порядок/ідемпотентність/dry-run/down раннера, відповідність
  індексів міграцій `MongoService.INDEXES`, заміна legacy-індексу, copy/resume/verify/export/import на фейках.
* Тести з реальною MongoDB (бази `podcasts_migr_test*`, які видаляються після тесту) запускаються явно:
  `cd backend && RUN_REAL_MIGRATION_TESTS=1 ../.venv/bin/python -m pytest -q tests/test_migrations.py -k real`.
