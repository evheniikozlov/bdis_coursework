"""Neo4j сервіс — реалізує Міша.

Використовує neo4j async driver для графових запитів.
Вузли: Person, Show, Episode.
Зв'язки: HOSTS, BELONGS_TO, APPEARED_IN.
Рекомендації: by topic, by guest, collaboration graph.

Модель графа:

    (Person)-[:HOSTS]->(Show)
    (Episode)-[:BELONGS_TO]->(Show)
    (Person)-[:APPEARED_IN]->(Episode)
"""

from __future__ import annotations

import logging
import time
from typing import Any

from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncManagedTransaction
from neo4j.exceptions import ServiceUnavailable

from app.config import settings
from app.models.person import PersonDetail
from app.services.base import Neo4jServiceBase

log = logging.getLogger(__name__)

# Межі для параметра depth у collaboration_graph (кожен рівень — окремий
# запит; на великих даних глибина > 3 охоплює майже весь граф).
MIN_DEPTH = 1
MAX_DEPTH = 3

# Максимум вузлів у відповіді collaboration_graph, щоб відповідь API
# залишалась придатною для відображення.
MAX_GRAPH_NODES = 200

# Обмеження fan-out для «супервузлів». У даних ~800 людей на ~2 млн епізодів (корпус
# проходиться циклічно з новими id), тож кожна людина має тисячі APPEARED_IN. Повний обхід
# усіх зв'язків кожного вузла frontier коштував 1,2 с на рівень і 1,1 с на ребра (2-й рівень
# мережі співпраці — 2,5 с). Для мережі беремо перші COLLAB_FANOUT зв'язків кожної людини
# (у record-форматі Neo4j нові зв'язки додаються на початок ланцюжка, тобто це переважно
# найсвіжіші появи). Виміряно: 20 мс на рівень, ~55 мс на ребра; 90–97 % вузлів і ~90 % ребер
# збігаються з повним обходом (появи в циклах корпусу повторюють тих самих співгостей).
COLLAB_FANOUT = 100

# Те саме для «випусків із тим самим гостем»: перші 200 появ кожного гостя епізоду. На 8 млн
# епізодів (~25 тис. появ на людину) повний обхід із сортуванням за датою — 1,5–5,3 с, з лімітом —
# 2–94 мс; епізоди з кількома спільними гостями так само йдуть першими.
RECOMMEND_FANOUT = 200

# Максимальний розмір пакета для одного UNWIND-запиту. Великі списки
# розбиваються на частини, щоб не створювати гігантських транзакцій.
BULK_CHUNK_SIZE = 1000


# ---------------------------------------------------------------------------
# Cypher-запити
# ---------------------------------------------------------------------------

CONSTRAINTS = (
    "CREATE CONSTRAINT person_id_unique IF NOT EXISTS "
    "FOR (p:Person) REQUIRE p.person_id IS UNIQUE",
    "CREATE CONSTRAINT show_id_unique IF NOT EXISTS "
    "FOR (s:Show) REQUIRE s.show_id IS UNIQUE",
    "CREATE CONSTRAINT episode_id_unique IF NOT EXISTS "
    "FOR (e:Episode) REQUIRE e.episode_id IS UNIQUE",
)

UPSERT_SHOWS = """
UNWIND $shows AS row
MERGE (s:Show {show_id: row.show_id})
SET s.show_title = row.show_title,
    s.topics     = row.topics
"""

UPSERT_EPISODES = """
UNWIND $episodes AS row
MATCH (s:Show {show_id: row.show_id})
MERGE (e:Episode {episode_id: row.episode_id})
SET e.title        = row.title,
    e.published    = row.published,
    e.duration_sec = row.duration_sec
MERGE (e)-[:BELONGS_TO]->(s)
"""

UPSERT_HOSTS = """
UNWIND $hosts AS row
MATCH (s:Show {show_id: row.show_id})
MERGE (p:Person {person_id: row.person_id})
SET p.name = CASE WHEN row.name <> '' THEN row.name ELSE coalesce(p.name, '') END
MERGE (p)-[:HOSTS]->(s)
"""

# Ім'я оновлюється лише тоді, коли воно непорожнє: якщо в одному епізоді
# ім'я гостя відоме, а в іншому ні, порожній рядок не затре вже відоме ім'я.
UPSERT_GUESTS = """
UNWIND $guests AS row
MATCH (e:Episode {episode_id: row.episode_id})
MERGE (p:Person {person_id: row.person_id})
SET p.name = CASE WHEN row.name <> '' THEN row.name ELSE coalesce(p.name, '') END
MERGE (p)-[:APPEARED_IN]->(e)
"""

# Pattern comprehension [(шаблон) | вираз] будує список прямо в RETURN:
# немає декартового добутку, як при двох OPTIONAL MATCH поспіль, і немає
# null-значень, які потім треба відфільтровувати. Дублікатів теж немає,
# бо MERGE гарантує один зв'язок HOSTS/APPEARED_IN на пару вузлів.
PERSON_DETAIL = """
MATCH (p:Person {person_id: $person_id})
CALL (p) {
    MATCH (p)-[:APPEARED_IN]->(e:Episode)
    WITH e SKIP $offset LIMIT $limit
    MATCH (e)-[:BELONGS_TO]->(s:Show)
    RETURN collect({
        episode_id: e.episode_id,
        title:      e.title,
        show_title: s.show_title,
        published:  e.published
    }) AS appearances
}
CALL (p) {
    MATCH (p)-[:APPEARED_IN]->(:Episode)-[:BELONGS_TO]->(s:Show)
    WHERE $with_by_show
    WITH s, count(*) AS n ORDER BY n DESC, s.show_id
    RETURN collect({show_id: s.show_id, show_title: s.show_title, count: n}) AS by_show
}
RETURN p.person_id AS person_id,
       coalesce(p.name, '') AS name,
       [(p)-[:HOSTS]->(s:Show) | s {.show_id, .show_title}] AS hosted_shows,
       COUNT { (p)-[:APPEARED_IN]->(:Episode) } AS total,
       appearances,
       by_show
"""

GUEST_APPEARANCES = """
MATCH (:Person {person_id: $person_id})-[:APPEARED_IN]->(e:Episode)
      -[:BELONGS_TO]->(s:Show)
RETURN e.episode_id AS episode_id,
       e.title      AS title,
       s.show_id    AS show_id,
       s.show_title AS show_title,
       e.published  AS published
ORDER BY e.published DESC
"""

RECOMMEND_BY_TOPIC = """
MATCH (s1:Show {show_id: $show_id})
MATCH (s2:Show)
WHERE s2 <> s1
WITH s2, [t IN coalesce(s2.topics, []) WHERE t IN coalesce(s1.topics, [])] AS common
WHERE size(common) > 0
RETURN s2.show_id    AS show_id,
       s2.show_title AS show_title,
       s2.topics     AS topics,
       common,
       size(common)  AS score
ORDER BY score DESC, show_id
LIMIT $limit
"""

# Якщо в двох епізодів кілька спільних гостей, без агрегації епізод
# повторився б у результаті кілька разів, тому гостей збираємо в список.
# Спершу рахуємо score і сортуємо лише за властивостями e2, LIMIT — і тільки для
# топ-N шукаємо шоу. Гість має тисячі епізодів (1,5 млн епізодів / 800 людей),
# тож розгортання BELONGS_TO для всіх кандидатів до LIMIT коштувало p95 ~85 мс → ~31 мс.
RECOMMEND_BY_GUEST = """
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
"""

# Один рівень пошуку в ширину (BFS): усі люди, що виступали в одному
# епізоді з кимось із frontier і ще не відвідані.
# Обхід кожного вузла обмежено $fanout зв'язками (див. COLLAB_FANOUT).
COLLAB_NEXT_LEVEL = """
UNWIND $frontier AS fid
MATCH (a:Person {person_id: fid})
CALL (a) {
    MATCH (a)-[:APPEARED_IN]->(e:Episode)
    WITH e LIMIT $fanout
    MATCH (e)<-[:APPEARED_IN]-(b:Person)
    RETURN b
}
WITH DISTINCT b
WHERE NOT b.person_id IN $visited
RETURN b.person_id AS person_id, coalesce(b.name, '') AS name
ORDER BY person_id
LIMIT $limit
"""

# Ребра між усіма знайденими людьми (включно з центром) зі
# вагою = кількість спільних епізодів. id(a) < id(b) прибирає дублікати
# ребер у протилежному напрямку.
# Вага рахується у вибірці перших $fanout появ людини a (див. COLLAB_FANOUT).
COLLAB_EDGES = """
UNWIND $ids AS aid
MATCH (a:Person {person_id: aid})
CALL (a) {
    MATCH (a)-[:APPEARED_IN]->(e:Episode)
    WITH e LIMIT $fanout
    MATCH (e)<-[:APPEARED_IN]-(b:Person)
    WHERE b.person_id IN $ids AND a.person_id < b.person_id
    RETURN b, count(DISTINCT e) AS weight
}
RETURN a.person_id AS `from`, b.person_id AS `to`, weight
ORDER BY weight DESC
"""

# ---------------------------------------------------------------------------
# Нові графові запити (багаторівневі зв'язки)
# ---------------------------------------------------------------------------

# Пошук гостей по імені + кількість появ та шоу (2 рівні: Person→Episode→Show)
SEARCH_PERSONS = """
MATCH (p:Person)
WHERE toLower(p.name) CONTAINS toLower($name)
OPTIONAL MATCH (p)-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(s:Show)
WITH p, count(DISTINCT e) AS episodes, count(DISTINCT s) AS shows
RETURN p.person_id AS person_id, p.name AS name, episodes, shows
ORDER BY episodes DESC
LIMIT $limit
"""

# Спільні гості між двома шоу — 4 рівні зв'язків:
# (Show1) ← [:BELONGS_TO] - (Episode1) ← [:APPEARED_IN] - (Guest)
#   - [:APPEARED_IN] → (Episode2) - [:BELONGS_TO] → (Show2)
# Гості кожного шоу збираються ОКРЕМО (від шоу до гостей, до ~14,5 тис. епізодів на шоу) і
# перетинаються. Шлях s1←e1←g→e2→s2 одним MATCH розгортав від гостя всі його тисячі появ
# (супервузол), а collect(DISTINCT e.title) читав назви всіх ~29 тис. епізодів. Тепер назви
# читаються лише з перших 50 епізодів гостя в кожному шоу. Найбільші шоу: ~1,1 с (старий запит) →
# ~40 мс «теплим» кешем; набір гостей і total_appearances ідентичні.
COMMON_GUESTS = """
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
"""

# Найкоротший шлях між двома гостями через спільні епізоди — shortestPath
SHORTEST_PATH = """
MATCH (p1:Person {person_id: $person_id_1}),
      (p2:Person {person_id: $person_id_2}),
      path = shortestPath((p1)-[:APPEARED_IN|BELONGS_TO*]-(p2))
RETURN [n IN nodes(path) |
  CASE
    WHEN n:Person  THEN {type: 'person',  id: n.person_id,  label: n.name}
    WHEN n:Episode THEN {type: 'episode', id: n.episode_id, label: n.title}
    WHEN n:Show    THEN {type: 'show',    id: n.show_id,    label: n.show_title}
  END
] AS path_nodes,
length(path) AS path_length
"""

# Топ гостей по різноманітності шоу — 3 рівні: Person → Episode → Show
TOP_GUESTS = """
MATCH (p:Person)-[:APPEARED_IN]->(e:Episode)-[:BELONGS_TO]->(s:Show)
WITH p, count(DISTINCT s) AS shows_count, count(DISTINCT e) AS episodes_count,
     collect(DISTINCT s.show_title)[..5] AS show_names
WHERE shows_count > 1
RETURN p.person_id AS person_id, p.name AS name,
       shows_count, episodes_count, show_names
ORDER BY shows_count DESC, episodes_count DESC
LIMIT $limit
"""

# Список шоу зі статистикою (к-сть епізодів, к-сть унікальних гостей)
LIST_SHOWS_ALL = """
MATCH (s:Show)
OPTIONAL MATCH (e:Episode)-[:BELONGS_TO]->(s)
OPTIONAL MATCH (p:Person)-[:APPEARED_IN]->(e)
WITH s, count(DISTINCT e) AS episode_count, count(DISTINCT p) AS guest_count
RETURN s.show_id AS show_id, s.show_title AS show_title, s.topics AS topics,
       episode_count, guest_count
ORDER BY episode_count DESC
LIMIT $limit
"""

LIST_SHOWS_BY_TOPIC = """
MATCH (s:Show)
WHERE $topic IN s.topics
OPTIONAL MATCH (e:Episode)-[:BELONGS_TO]->(s)
OPTIONAL MATCH (p:Person)-[:APPEARED_IN]->(e)
WITH s, count(DISTINCT e) AS episode_count, count(DISTINCT p) AS guest_count
RETURN s.show_id AS show_id, s.show_title AS show_title, s.topics AS topics,
       episode_count, guest_count
ORDER BY episode_count DESC
LIMIT $limit
"""

# Агрегація count() без групування завжди повертає рівно один рядок
# (з 0, якщо вузлів немає), тому ланцюжок MATCH ... WITH count(...) не
# "обривається" на порожній базі. Neo4j бере ці лічильники зі сховища
# статистики, а не перебирає вузли, тому запит миттєвий.
# Видалення епізоду: DETACH DELETE прибирає вузол разом із зв'язками
# BELONGS_TO / APPEARED_IN; вузли Person і Show лишаються (у них можуть
# бути інші епізоди).
DELETE_EPISODE = """
MATCH (e:Episode {episode_id: $episode_id})
WITH e, e.episode_id AS id
DETACH DELETE e
RETURN count(id) AS deleted
"""

TOTAL_NODES = """
MATCH (p:Person)  WITH count(p) AS persons
MATCH (e:Episode) WITH persons, count(e) AS episodes
MATCH (s:Show)
RETURN persons, episodes, count(s) AS shows
"""


# ---------------------------------------------------------------------------
# Допоміжні функції (чисті, без звернень до БД — легко тестувати)
# ---------------------------------------------------------------------------


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def build_graph_rows(episodes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Перетворює список епізодів на рядки для UNWIND-запитів.

    Повертає словник із ключами shows / episodes / hosts / guests.
    Шоу дедуплікуються за show_id (останній запис перемагає), щоб один
    UNWIND не оновлював той самий вузол сотні разів.
    """
    shows: dict[str, dict[str, Any]] = {}
    eps: list[dict[str, Any]] = []
    hosts: list[dict[str, Any]] = []
    guests: list[dict[str, Any]] = []

    for ep in episodes:
        show_id = ep["show_id"]
        episode_id = ep["episode_id"]

        shows[show_id] = {
            "show_id": show_id,
            "show_title": ep.get("show_title") or "",
            "topics": list(ep.get("topics") or []),
        }
        eps.append(
            {
                "episode_id": episode_id,
                "show_id": show_id,
                "title": ep.get("title") or "",
                "published": str(ep.get("published") or ""),
                "duration_sec": int(ep.get("duration_sec") or 0),
            }
        )
        host_names = ep.get("host_names") or []
        for i, host_id in enumerate(ep.get("host_ids") or []):
            hosts.append({
                "person_id": host_id,
                "show_id": show_id,
                "name": host_names[i] if i < len(host_names) else "",
            })

        names = ep.get("guest_names") or []
        for i, guest_id in enumerate(ep.get("guest_ids") or []):
            guests.append(
                {
                    "person_id": guest_id,
                    "name": names[i] if i < len(names) and names[i] else "",
                    "episode_id": episode_id,
                }
            )

    return {
        "shows": list(shows.values()),
        "episodes": eps,
        "hosts": hosts,
        "guests": guests,
    }


def clamp_depth(depth: int) -> int:
    return max(MIN_DEPTH, min(MAX_DEPTH, int(depth)))


# ---------------------------------------------------------------------------
# Сервіс
# ---------------------------------------------------------------------------


class Neo4jService(Neo4jServiceBase):
    """Реальна реалізація графового сервісу на Neo4j."""

    def __init__(self) -> None:
        self.driver: AsyncDriver | None = None

    # --- Життєвий цикл ---

    async def startup(self) -> None:
        if self.driver is not None:  # повторний startup після збою — без витоку драйвера
            await self.driver.close()
        self.driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_username, settings.neo4j_password),
            # Короткі таймаути: якщо Neo4j лежить, запис має швидко впасти і
            # піти в outbox, а не блокувати генератор на 30 с за замовчуванням.
            connection_timeout=3.0,
            connection_acquisition_timeout=5.0,
            # execute_write() сам повторює транзієнтні помилки (deadlock при
            # паралельних MERGE одних і тих самих Person/Show, перевибори лідера)
            # з експоненційною затримкою — але не довше за цей ліміт.
            max_transaction_retry_time=5.0,
        )
        # Кидаємо ServiceUnavailable, якщо БД недоступна — dependencies
        # залогує WARNING і повторить startup пізніше (застосунок не падає).
        await self.driver.verify_connectivity()

        async with self.driver.session() as session:
            for query in CONSTRAINTS:
                await session.run(query)
        log.info("Neo4jService started (%s)", settings.neo4j_uri)

    async def shutdown(self) -> None:
        if self.driver is not None:
            await self.driver.close()
            self.driver = None

    def _require_driver(self) -> AsyncDriver:
        if self.driver is None:
            # ServiceUnavailable => HTTP 503 (component=neo4j), а не 500
            raise ServiceUnavailable("Neo4jService is not started")
        return self.driver

    async def ping(self) -> float:
        t0 = time.perf_counter()
        async with self._require_driver().session() as session:
            result = await session.run("RETURN 1 AS ok")
            await result.consume()
        return round((time.perf_counter() - t0) * 1000, 2)

    # --- Запис ---

    @staticmethod
    async def _write_rows(
        tx: AsyncManagedTransaction, rows: dict[str, list[dict[str, Any]]]
    ) -> None:
        # Порядок важливий: Episode шукає вже створений Show,
        # Guest — вже створений Episode.
        if rows["shows"]:
            await tx.run(UPSERT_SHOWS, shows=rows["shows"])
        if rows["episodes"]:
            await tx.run(UPSERT_EPISODES, episodes=rows["episodes"])
        if rows["hosts"]:
            await tx.run(UPSERT_HOSTS, hosts=rows["hosts"])
        if rows["guests"]:
            await tx.run(UPSERT_GUESTS, guests=rows["guests"])

    async def upsert_episode_graph(self, episode: dict[str, Any]) -> None:
        t0 = time.perf_counter()
        rows = build_graph_rows([episode])
        async with self._require_driver().session() as session:
            await session.execute_write(self._write_rows, rows)
        log.debug("neo4j.upsert %.1fms id=%s", (time.perf_counter() - t0) * 1000, episode.get("episode_id"))

    async def bulk_upsert_graph(self, episodes: list[dict[str, Any]]) -> int:
        if not episodes:
            return 0
        t0 = time.perf_counter()
        async with self._require_driver().session() as session:
            for chunk in _chunks(episodes, BULK_CHUNK_SIZE):
                rows = build_graph_rows(chunk)
                await session.execute_write(self._write_rows, rows)
        log.debug("neo4j.bulk_upsert %.1fms batch=%d", (time.perf_counter() - t0) * 1000, len(episodes))
        return len(episodes)

    @staticmethod
    async def _delete_tx(tx: AsyncManagedTransaction, episode_id: str) -> int:
        result = await tx.run(DELETE_EPISODE, episode_id=episode_id)
        record = await result.single()
        return int(record["deleted"]) if record else 0

    async def delete_episode(self, episode_id: str) -> bool:
        t0 = time.perf_counter()
        async with self._require_driver().session() as session:
            deleted = await session.execute_write(self._delete_tx, episode_id)
        log.debug("neo4j.delete %.1fms id=%s deleted=%s", (time.perf_counter() - t0) * 1000, episode_id, deleted)
        return deleted > 0

    # --- Читання ---

    async def _read_all(self, query: str, **params: Any) -> list[dict[str, Any]]:
        t0 = time.perf_counter()
        async with self._require_driver().session() as session:
            result = await session.run(query, **params)
            rows = [record.data() async for record in result]
        if log.isEnabledFor(logging.DEBUG):
            first = query.strip().splitlines()[0][:60]
            log.debug("neo4j.read %.1fms rows=%d (%s)", (time.perf_counter() - t0) * 1000, len(rows), first)
        return rows

    async def get_person_detail(
        self, person_id: str, offset: int = 0, limit: int = 100
    ) -> PersonDetail | None:
        offset, limit = max(0, int(offset)), max(1, int(limit))
        # Розподіл по шоу — O(кількість появ); рахуємо лише для першої сторінки (наступні — «Показати ще»).
        rows = await self._read_all(PERSON_DETAIL, person_id=person_id, offset=offset, limit=limit,
                                    with_by_show=offset == 0)
        if not rows:
            return None
        row = rows[0]
        hosted = sorted(row["hosted_shows"], key=lambda s: s["show_id"])
        # Порядок — ланцюжок зв'язків вузла (нещодавно додані першими), БЕЗ сортування за датою:
        # ORDER BY published читав би всі ~2,5–25 тис. епізодів людини (1,5–3 с на 8 млн), а так
        # сторінка коштує O(limit) — 1–40 мс за будь-якого обсягу.
        appearances = row["appearances"]
        return PersonDetail(
            person_id=row["person_id"],
            name=row["name"],
            hosted_shows=hosted,
            guest_appearances=appearances,
            total_appearances=int(row["total"]),
            appearances_by_show=row["by_show"],
            appearances_offset=offset,
            appearances_limit=limit,
        )

    async def get_guest_appearances(self, person_id: str) -> list[dict[str, Any]]:
        return await self._read_all(GUEST_APPEARANCES, person_id=person_id)

    async def recommend_by_topic(
        self, show_id: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        return await self._read_all(
            RECOMMEND_BY_TOPIC, show_id=show_id, limit=max(0, int(limit))
        )

    async def recommend_by_guest(
        self, episode_id: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        return await self._read_all(
            RECOMMEND_BY_GUEST, episode_id=episode_id, limit=max(0, int(limit)),
            fanout=RECOMMEND_FANOUT,
        )

    async def collaboration_graph(
        self, person_id: str, depth: int = 2
    ) -> dict[str, Any]:
        depth = clamp_depth(depth)
        nodes: list[dict[str, Any]] = []
        visited = [person_id]
        frontier = [person_id]

        for level in range(1, depth + 1):
            remaining = MAX_GRAPH_NODES - len(nodes)
            if not frontier or remaining <= 0:
                break
            found = await self._read_all(
                COLLAB_NEXT_LEVEL, frontier=frontier, visited=visited, limit=remaining,
                fanout=COLLAB_FANOUT,
            )
            for row in found:
                row["distance"] = level
            nodes.extend(found)
            frontier = [row["person_id"] for row in found]
            visited.extend(frontier)

        ids = visited
        edges = await self._read_all(COLLAB_EDGES, ids=ids, fanout=COLLAB_FANOUT) if nodes else []

        return {
            "center": person_id,
            "depth": depth,
            "fanout": COLLAB_FANOUT,
            "nodes": nodes,
            "edges": edges,
        }

    async def search_persons(
        self, name: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        return await self._read_all(SEARCH_PERSONS, name=name, limit=max(1, int(limit)))

    async def common_guests(
        self, show_id_1: str, show_id_2: str
    ) -> list[dict[str, Any]]:
        return await self._read_all(COMMON_GUESTS, show_id_1=show_id_1, show_id_2=show_id_2)

    async def shortest_path(
        self, person_id_1: str, person_id_2: str
    ) -> dict[str, Any]:
        rows = await self._read_all(SHORTEST_PATH, person_id_1=person_id_1, person_id_2=person_id_2)
        if not rows:
            return {"path_nodes": [], "path_length": -1}
        return rows[0]

    async def top_guests(self, limit: int = 20) -> list[dict[str, Any]]:
        return await self._read_all(TOP_GUESTS, limit=max(1, int(limit)))

    async def list_shows(
        self, topic: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if topic:
            return await self._read_all(LIST_SHOWS_BY_TOPIC, topic=topic, limit=max(1, int(limit)))
        return await self._read_all(LIST_SHOWS_ALL, limit=max(1, int(limit)))

    async def total_nodes(self) -> dict[str, int]:
        rows = await self._read_all(TOTAL_NODES)
        if not rows:
            return {"persons": 0, "episodes": 0, "shows": 0}
        row = rows[0]
        return {
            "persons": row["persons"],
            "episodes": row["episodes"],
            "shows": row["shows"],
        }

    async def drop_all(self) -> None:
        # Порціями в окремих транзакціях (auto-commit сесії): один DETACH DELETE на мільйонах вузлів
        # перевищує db.memory.transaction.total.max. Спершу зв'язки, потім вузли: DETACH DELETE порції
        # вузлів, де трапляються супервузли (гість із ~8 000 появ), видаляв би мільйони зв'язків в одній
        # транзакції — на 2,4 млн епізодів це вичерпувало купу JVM (OutOfMemoryError, Neo4j падав).
        async with self._require_driver().session() as session:
            for q in (
                "MATCH ()-[r]->() CALL (r) { DELETE r } IN TRANSACTIONS OF 20000 ROWS",
                "MATCH (n) CALL (n) { DELETE n } IN TRANSACTIONS OF 20000 ROWS",
            ):
                result = await session.run(q)
                await result.consume()
        log.info("Neo4j: all nodes deleted")
