"""Фільтри й сортування пошуку мають сенс: різні межі тривалості → різний total і
кількість сторінок; сортування змінює порядок видачі (вимога до UI-фільтрації)."""

from __future__ import annotations

import pytest

from tests.conftest import make_episode


@pytest.fixture
async def seeded(client):
    for i in range(30):
        ep = make_episode(i, title=f"Епізод {i} про машинне навчання", duration_sec=600 + i * 120,
                          published=f"20{10 + i % 15:02d}-05-01", year=2010 + i % 15)
        r = await client.post("/api/episodes", json=ep)
        assert r.status_code in (200, 201)
    return client


async def _search(client, **kw):
    r = await client.post("/api/search", json={"query": "машинне навчання", "page_size": 5, **kw})
    assert r.status_code == 200
    return r.json()


async def test_duration_filter_changes_total_and_pages(seeded):
    all_ = await _search(seeded)
    upto_40 = await _search(seeded, max_duration=40 * 60)
    from_40_to_50 = await _search(seeded, min_duration=40 * 60, max_duration=50 * 60)
    assert all_["total"] == 30
    assert upto_40["total"] != from_40_to_50["total"]
    assert upto_40["total"] + from_40_to_50["total"] <= all_["total"] + 1  # межа 40 хв може потрапити в обидва
    for h in from_40_to_50["hits"]:
        assert 40 * 60 <= h["duration_sec"] <= 50 * 60
    for h in upto_40["hits"]:
        assert h["duration_sec"] <= 40 * 60


async def test_sorting(seeded):
    longest = await _search(seeded, sort="longest")
    shortest = await _search(seeded, sort="shortest")
    newest = await _search(seeded, sort="newest")
    d = [h["duration_sec"] for h in longest["hits"]]
    assert d == sorted(d, reverse=True) and d[0] == 600 + 29 * 120
    d = [h["duration_sec"] for h in shortest["hits"]]
    assert d == sorted(d) and d[0] == 600
    p = [h["published"] for h in newest["hits"]]
    assert p == sorted(p, reverse=True)


async def test_sort_is_part_of_cache_key():
    from app.application.cache import search_cache_key
    from app.models.search import SearchRequest

    a = search_cache_key(1, SearchRequest(query="x"))
    b = search_cache_key(1, SearchRequest(query="x", sort="longest"))
    assert a != b and a == search_cache_key(1, SearchRequest(query="x", sort="relevance"))


async def test_invalid_sort_rejected(client):
    r = await client.post("/api/search", json={"query": "x", "sort": "random"})
    assert r.status_code == 422
