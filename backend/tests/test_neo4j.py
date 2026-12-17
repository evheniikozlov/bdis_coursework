"""Тести Neo4j — Міша, гілка feature/neo4j.

Дві групи:
1. Модульні тести чистих функцій (build_graph_rows, clamp_depth) —
   працюють без бази даних.
2. Інтеграційні тести з реальним Neo4j — автоматично пропускаються,
   якщо Neo4j недоступний (наприклад, не запущено `docker compose up -d neo4j`).

Усі тестові вузли мають id з префіксом TEST_PREFIX, і після кожного тесту
видаляються ЛИШЕ вони — дані розробки в базі не зачіпаються.
"""

from __future__ import annotations

import pytest

from app.services.neo4j_service import (
    MAX_DEPTH,
    MIN_DEPTH,
    Neo4jService,
    build_graph_rows,
    clamp_depth,
)

TEST_PREFIX = "t_neo4j_"


def _id(name: str) -> str:
    return TEST_PREFIX + name


def make_episode(
    n: int,
    *,
    show: str = "show_a",
    show_title: str = "Test Podcast",
    topics: list[str] | None = None,
    hosts: list[str] | None = None,
    guests: list[tuple[str, str]] | None = None,
    published: str = "2024-01-15",
) -> dict:
    guests = guests if guests is not None else [("guest_1", "Alice Test")]
    return {
        "episode_id": _id(f"ep_{n:03d}"),
        "show_id": _id(show),
        "show_title": show_title,
        "title": f"Test Episode {n}",
        "topics": topics if topics is not None else ["ml", "science"],
        "host_ids": [_id(h) for h in (hosts if hosts is not None else ["host_1"])],
        "guest_ids": [_id(g) for g, _ in guests],
        "guest_names": [name for _, name in guests],
        "published": published,
        "duration_sec": 1800,
    }


SAMPLE_EPISODE = make_episode(
    1, guests=[("guest_1", "Alice Test"), ("guest_2", "Bob Test")]
)


# ---------------------------------------------------------------------------
# 1. Модульні тести (без БД)
# ---------------------------------------------------------------------------


class TestBuildGraphRows:
    def test_splits_episode_into_rows(self):
        rows = build_graph_rows([SAMPLE_EPISODE])

        assert rows["shows"] == [
            {"show_id": _id("show_a"), "show_title": "Test Podcast", "topics": ["ml", "science"]}
        ]
        assert rows["episodes"][0]["episode_id"] == _id("ep_001")
        assert rows["episodes"][0]["show_id"] == _id("show_a")
        # build_graph_rows додає ім'я ведучого (host_names); у SAMPLE_EPISODE його немає → ""
        assert rows["hosts"] == [{"person_id": _id("host_1"), "show_id": _id("show_a"), "name": ""}]
        assert [g["name"] for g in rows["guests"]] == ["Alice Test", "Bob Test"]

    def test_deduplicates_shows(self):
        rows = build_graph_rows([make_episode(1), make_episode(2), make_episode(3)])
        assert len(rows["shows"]) == 1
        assert len(rows["episodes"]) == 3

    def test_missing_guest_names_become_empty(self):
        ep = make_episode(1)
        ep["guest_ids"] = [_id("g1"), _id("g2")]
        ep["guest_names"] = ["Only One"]
        rows = build_graph_rows([ep])
        assert [g["name"] for g in rows["guests"]] == ["Only One", ""]

    def test_missing_optional_fields(self):
        rows = build_graph_rows([{"episode_id": "e", "show_id": "s"}])
        assert rows["shows"] == [{"show_id": "s", "show_title": "", "topics": []}]
        assert rows["episodes"][0]["duration_sec"] == 0
        assert rows["hosts"] == [] and rows["guests"] == []


def test_clamp_depth():
    assert clamp_depth(0) == MIN_DEPTH
    assert clamp_depth(-5) == MIN_DEPTH
    assert clamp_depth(2) == 2
    assert clamp_depth(100) == MAX_DEPTH


# ---------------------------------------------------------------------------
# 2. Інтеграційні тести з реальним Neo4j
# ---------------------------------------------------------------------------


# Причина першої невдалої спроби підключення. Запам'ятовуємо її, щоб не
# стукати в БД з неправильним паролем на кожен тест: після кількох помилок
# Neo4j вмикає AuthenticationRateLimit і тимчасово блокує вхід.
_unavailable_reason: str | None = None


@pytest.fixture
async def neo4j_service():
    global _unavailable_reason
    if _unavailable_reason is not None:
        pytest.skip(_unavailable_reason)

    service = Neo4jService()
    try:
        await service.startup()
    except Exception as exc:  # ServiceUnavailable, AuthError, OSError...
        await service.shutdown()
        _unavailable_reason = f"Neo4j недоступний: {exc}"
        pytest.skip(_unavailable_reason)

    async def cleanup():
        async with service.driver.session() as session:
            await session.run(
                "MATCH (n) WHERE n:Person OR n:Show OR n:Episode "
                "WITH n, coalesce(n.person_id, n.show_id, n.episode_id) AS id "
                "WHERE id STARTS WITH $prefix "
                "DETACH DELETE n",
                prefix=TEST_PREFIX,
            )

    await cleanup()
    yield service
    await cleanup()
    await service.shutdown()


async def _count(service: Neo4jService, query: str, **params) -> int:
    async with service.driver.session() as session:
        result = await session.run(query, **params)
        record = await result.single()
        return record["c"]


async def test_upsert_creates_nodes_and_relationships(neo4j_service):
    await neo4j_service.upsert_episode_graph(SAMPLE_EPISODE)

    assert await _count(neo4j_service, "MATCH (e:Episode {episode_id: $id}) RETURN count(e) AS c", id=_id("ep_001")) == 1
    assert await _count(neo4j_service, "MATCH (s:Show {show_id: $id}) RETURN count(s) AS c", id=_id("show_a")) == 1
    assert await _count(
        neo4j_service,
        "MATCH (p:Person) WHERE p.person_id IN $ids RETURN count(p) AS c",
        ids=[_id("host_1"), _id("guest_1"), _id("guest_2")],
    ) == 3

    assert await _count(
        neo4j_service,
        "MATCH (:Episode {episode_id: $e})-[r:BELONGS_TO]->(:Show {show_id: $s}) RETURN count(r) AS c",
        e=_id("ep_001"), s=_id("show_a"),
    ) == 1
    assert await _count(
        neo4j_service,
        "MATCH (:Person {person_id: $p})-[r:HOSTS]->(:Show {show_id: $s}) RETURN count(r) AS c",
        p=_id("host_1"), s=_id("show_a"),
    ) == 1
    assert await _count(
        neo4j_service,
        "MATCH (:Person)-[r:APPEARED_IN]->(:Episode {episode_id: $e}) RETURN count(r) AS c",
        e=_id("ep_001"),
    ) == 2


async def test_upsert_is_idempotent(neo4j_service):
    """Повторне завантаження того самого епізоду не дублює вузли/зв'язки."""
    await neo4j_service.upsert_episode_graph(SAMPLE_EPISODE)
    await neo4j_service.upsert_episode_graph(SAMPLE_EPISODE)

    assert await _count(neo4j_service, "MATCH (e:Episode {episode_id: $id}) RETURN count(e) AS c", id=_id("ep_001")) == 1
    assert await _count(
        neo4j_service,
        "MATCH (:Person)-[r:APPEARED_IN]->(:Episode {episode_id: $e}) RETURN count(r) AS c",
        e=_id("ep_001"),
    ) == 2


async def test_empty_name_does_not_overwrite_known_name(neo4j_service):
    await neo4j_service.upsert_episode_graph(make_episode(1, guests=[("guest_1", "Alice Test")]))
    await neo4j_service.upsert_episode_graph(make_episode(2, guests=[("guest_1", "")]))

    person = await neo4j_service.get_person_detail(_id("guest_1"))
    assert person is not None
    assert person.name == "Alice Test"


async def _count_test_nodes(svc, label: str, key: str) -> int:
    """Лише тестові вузли (префікс TEST_PREFIX): глобальний total_nodes() змінюється, якщо паралельно
    працює генератор, і тест ставав «плаваючим»."""
    async with svc.driver.session() as s:
        r = await s.run(f"MATCH (n:{label}) WHERE n.{key} STARTS WITH $p RETURN count(n) AS c", p=TEST_PREFIX)
        return (await r.single())["c"]


async def test_bulk_upsert_graph(neo4j_service):
    count = await neo4j_service.bulk_upsert_graph([make_episode(1), make_episode(2)])

    assert count == 2
    assert await _count_test_nodes(neo4j_service, "Episode", "episode_id") == 2
    assert await _count_test_nodes(neo4j_service, "Show", "show_id") == 1
    # Ідемпотентність: повторний MERGE тих самих епізодів не створює дублікатів
    await neo4j_service.bulk_upsert_graph([make_episode(1), make_episode(2)])
    assert await _count_test_nodes(neo4j_service, "Episode", "episode_id") == 2


async def test_bulk_upsert_empty_list(neo4j_service):
    assert await neo4j_service.bulk_upsert_graph([]) == 0


async def test_get_person_detail_guest(neo4j_service):
    await neo4j_service.upsert_episode_graph(SAMPLE_EPISODE)

    person = await neo4j_service.get_person_detail(_id("guest_1"))

    assert person is not None
    assert person.name == "Alice Test"
    assert person.total_appearances == 1
    assert person.guest_appearances[0]["episode_id"] == _id("ep_001")
    assert person.guest_appearances[0]["show_title"] == "Test Podcast"
    assert person.hosted_shows == []


async def test_get_person_detail_host(neo4j_service):
    await neo4j_service.bulk_upsert_graph([make_episode(1), make_episode(2)])

    person = await neo4j_service.get_person_detail(_id("host_1"))

    assert person is not None
    # Ведучий у двох епізодах одного шоу -> шоу має бути в списку ОДИН раз.
    assert person.hosted_shows == [{"show_id": _id("show_a"), "show_title": "Test Podcast"}]
    assert person.total_appearances == 0


async def test_get_person_detail_nonexistent(neo4j_service):
    assert await neo4j_service.get_person_detail(_id("nonexistent")) is None


async def test_get_person_detail_paging_and_by_show(neo4j_service):
    """Появи віддаються сторінками (нещодавно додані першими); total і розподіл по шоу — по ВСІХ появах."""
    await neo4j_service.bulk_upsert_graph(
        [make_episode(n, published=f"2024-01-{n:02d}") for n in range(1, 4)]
        + [make_episode(n, show="show_b", show_title="Other Podcast", published=f"2024-02-{n:02d}")
           for n in range(4, 6)]
    )
    # Порядок усередині сторінки — ланцюжок зв'язків (без сортування), тож перевіряємо контракт
    # пагінації: сторінки не перетинаються і разом дають усі появи.
    pages = [await neo4j_service.get_person_detail(_id("guest_1"), offset=o, limit=2) for o in (0, 2, 4)]
    first = pages[0]
    assert first is not None and first.total_appearances == 5
    assert [len(p.guest_appearances) for p in pages] == [2, 2, 1]
    ids = [a["episode_id"] for p in pages for a in p.guest_appearances]
    assert sorted(ids) == [_id(f"ep_{n:03d}") for n in range(1, 6)]
    assert (pages[1].appearances_offset, pages[1].appearances_limit) == (2, 2)
    assert [(r["show_id"], r["count"]) for r in first.appearances_by_show] == [
        (_id("show_a"), 3), (_id("show_b"), 2)]
    assert pages[1].appearances_by_show == []  # розподіл рахується лише для першої сторінки


async def test_common_guests(neo4j_service):
    """Спільні гості двох шоу: лише ті, хто був в обох; total = появи в A + появи в B."""
    await neo4j_service.bulk_upsert_graph(
        [
            make_episode(1, guests=[("guest_1", "A"), ("guest_2", "B")]),
            make_episode(2, guests=[("guest_1", "A")]),
            make_episode(3, show="show_b", show_title="Other", guests=[("guest_1", "A"), ("guest_3", "C")]),
        ]
    )
    rows = await neo4j_service.common_guests(_id("show_a"), _id("show_b"))
    assert [(r["person_id"], r["total_appearances"]) for r in rows] == [(_id("guest_1"), 3)]
    assert sorted(rows[0]["show1_episodes"]) == ["Test Episode 1", "Test Episode 2"]
    assert rows[0]["show2_episodes"] == ["Test Episode 3"]
    assert await neo4j_service.common_guests(_id("show_a"), _id("show_a")) == []


async def test_get_guest_appearances(neo4j_service):
    await neo4j_service.bulk_upsert_graph(
        [
            make_episode(1, published="2024-01-01"),
            make_episode(2, show="show_b", show_title="Other", published="2024-03-01"),
        ]
    )

    appearances = await neo4j_service.get_guest_appearances(_id("guest_1"))

    assert len(appearances) == 2
    # Відсортовано від найновішого.
    assert [a["episode_id"] for a in appearances] == [_id("ep_002"), _id("ep_001")]
    assert set(appearances[0]) == {"episode_id", "title", "show_id", "show_title", "published"}


async def test_recommend_by_topic(neo4j_service):
    await neo4j_service.bulk_upsert_graph(
        [
            make_episode(1, show="show_a", topics=["ml", "science"]),
            make_episode(2, show="show_b", show_title="Both", topics=["ml", "science"]),
            make_episode(3, show="show_c", show_title="One", topics=["ml", "history"]),
            make_episode(4, show="show_d", show_title="None", topics=["cooking"]),
        ]
    )

    # У БД можуть бути дані розробки (сотні шоу з тими ж темами) — беремо
    # великий limit і дивимось лише на тестові шоу (порядок зберігається).
    recs = await neo4j_service.recommend_by_topic(_id("show_a"), limit=100_000)
    recs = [r for r in recs if r["show_id"].startswith(TEST_PREFIX)]
    rec_ids = [r["show_id"] for r in recs]

    assert _id("show_a") not in rec_ids
    assert _id("show_d") not in rec_ids
    # Шоу з двома спільними темами — вище за шоу з однією.
    assert rec_ids.index(_id("show_b")) < rec_ids.index(_id("show_c"))
    first = next(r for r in recs if r["show_id"] == _id("show_b"))
    assert sorted(first["common"]) == ["ml", "science"]


async def test_recommend_by_topic_respects_limit(neo4j_service):
    await neo4j_service.bulk_upsert_graph(
        [make_episode(i, show=f"show_{i}", topics=["ml"]) for i in range(1, 6)]
    )
    recs = await neo4j_service.recommend_by_topic(_id("show_1"), limit=2)
    assert len(recs) == 2


async def test_recommend_by_guest(neo4j_service):
    await neo4j_service.bulk_upsert_graph(
        [
            make_episode(1, guests=[("guest_1", "Alice Test"), ("guest_2", "Bob Test")]),
            make_episode(2, guests=[("guest_1", "Alice Test"), ("guest_2", "Bob Test")]),
            make_episode(3, guests=[("guest_3", "Nobody")]),
        ]
    )

    recs = await neo4j_service.recommend_by_guest(_id("ep_001"))

    # Епізод 2 має двох спільних гостей, але повертається ОДИН раз.
    assert [r["episode_id"] for r in recs] == [_id("ep_002")]
    assert sorted(recs[0]["shared_guests"]) == ["Alice Test", "Bob Test"]


async def test_recommend_by_guest_unknown_episode(neo4j_service):
    assert await neo4j_service.recommend_by_guest(_id("nonexistent")) == []


async def test_collaboration_graph(neo4j_service):
    # guest_1 —(ep1)— guest_2 —(ep2)— guest_3
    await neo4j_service.bulk_upsert_graph(
        [
            make_episode(1, guests=[("guest_1", "A"), ("guest_2", "B")]),
            make_episode(2, guests=[("guest_2", "B"), ("guest_3", "C")]),
        ]
    )

    g1 = await neo4j_service.collaboration_graph(_id("guest_1"), depth=1)
    assert [n["person_id"] for n in g1["nodes"]] == [_id("guest_2")]

    g2 = await neo4j_service.collaboration_graph(_id("guest_1"), depth=2)
    distances = {n["person_id"]: n["distance"] for n in g2["nodes"]}
    assert distances == {_id("guest_2"): 1, _id("guest_3"): 2}
    edges = {(e["from"], e["to"]): e["weight"] for e in g2["edges"]}
    assert edges == {(_id("guest_1"), _id("guest_2")): 1, (_id("guest_2"), _id("guest_3")): 1}


async def test_collaboration_graph_unknown_person(neo4j_service):
    graph = await neo4j_service.collaboration_graph(_id("nonexistent"))
    assert graph["nodes"] == [] and graph["edges"] == []


async def test_total_nodes(neo4j_service):
    await neo4j_service.upsert_episode_graph(SAMPLE_EPISODE)
    totals = await neo4j_service.total_nodes()
    assert set(totals) == {"persons", "episodes", "shows"}
    assert totals["persons"] >= 3
    assert totals["episodes"] >= 1
    assert totals["shows"] >= 1


async def test_delete_episode_keeps_persons_and_show(neo4j_service):
    await neo4j_service.upsert_episode_graph(SAMPLE_EPISODE)
    assert await neo4j_service.delete_episode(_id("ep_001")) is True
    assert await neo4j_service.delete_episode(_id("ep_001")) is False
    assert await _count(neo4j_service, "MATCH (e:Episode {episode_id: $id}) RETURN count(e) AS c", id=_id("ep_001")) == 0
    # Show та Person лишаються — у них можуть бути інші епізоди
    assert await _count(neo4j_service, "MATCH (s:Show {show_id: $id}) RETURN count(s) AS c", id=_id("show_a")) == 1
    assert await _count(neo4j_service, "MATCH (p:Person {person_id: $id}) RETURN count(p) AS c", id=_id("guest_1")) == 1


async def test_ping(neo4j_service):
    assert await neo4j_service.ping() >= 0
