"""Тести Elasticsearch — Назар реалізує на гілці feature/elasticsearch."""

# TODO: Тести з реальним Elasticsearch (elasticsearch[async])
# Тест індексації: index doc -> refresh -> verify count
# Тест пошуку позитивний: index з унікальним словом -> search -> знайдено
# Тест пошуку негативний: search неіснуючого -> порожній результат
# Тест highlighting: перевірити що highlights містять підсвічені фрагменти
# Тест suggest: перевірити автодоповнення
# Тест faceted search: перевірити facets по topics


import os
import socket
from urllib.parse import urlparse

import pytest
import pytest_asyncio
from app.models.search import SearchRequest
from app.services.elasticsearch_service import ElasticService

ES_URL = os.environ.get("ELASTIC_URL", "http://localhost:9200")


def _es_reachable() -> bool:
    """Швидка TCP-перевірка, щоб тести пропускались (skip), а не падали без ES."""
    u = urlparse(ES_URL)
    try:
        with socket.create_connection((u.hostname or "localhost", u.port or 9200), timeout=0.5):
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _es_reachable(), reason=f"Elasticsearch недоступний ({ES_URL})")


@pytest_asyncio.fixture
async def es_service():
    service = ElasticService()
    service.index = "podcasts_episodes_test"
    try:
        await service.startup()
    except Exception as exc:
        await service.shutdown()
        pytest.skip(f"Elasticsearch недоступний: {exc}")
    yield service
    if await service.client.indices.exists(index=service.index):
        await service.client.indices.delete(index=service.index)
    await service.shutdown()


@pytest.mark.asyncio
async def test_delete_and_refresh(es_service):
    await es_service.index_episode({"episode_id": "ep_del_1", "title": "Видалити мене ZQXDELETE",
                                    "published": "2024-01-01"})
    await es_service.refresh()
    assert (await es_service.search(SearchRequest(query="ZQXDELETE"))).total == 1
    assert await es_service.delete_episode("ep_del_1") is True
    assert await es_service.delete_episode("ep_del_1") is False
    await es_service.refresh()
    assert (await es_service.search(SearchRequest(query="ZQXDELETE"))).total == 0


@pytest.mark.asyncio
async def test_ping(es_service):
    assert await es_service.ping() >= 0

@pytest.mark.asyncio
async def test_index_and_count(es_service):
    episode = {
        "episode_id": "ep_test_001",
        "show_title": "Test Show",
        "title": "Machine Learning Intro",
        "description": "An introduction to ML and AI.",
        "transcript": "Hello and welcome to the ML podcast XYZUNIQUE123.",
        "topics": ["ml", "ai"],
        "year": 2024,

        "duration_sec": 1200,
        "published": "2024-01-01"
    }
    
    await es_service.index_episode(episode)
    await es_service.client.indices.refresh(index=es_service.index)
    
    count = await es_service.total_indexed()
    assert count == 1

@pytest.mark.asyncio
async def test_search_positive(es_service):
    episode = {
        "episode_id": "ep_test_002",
        "show_title": "Data Science Podcast",
        "title": "Advanced Python",
        "description": "Deep dive into Python and data structures.",
        "transcript": "We discuss unique keyword XYZUNIQUE123 in Python.",
        "topics": ["python"],
        "year": 2024,

        "duration_sec": 1800,
        "published": "2024-02-01"
    }
    await es_service.index_episode(episode)
    await es_service.client.indices.refresh(index=es_service.index)

    request = SearchRequest(query="XYZUNIQUE123", page=1, page_size=10)
    response = await es_service.search(request)

    assert response.total >= 1
    assert response.hits[0].episode_id == "ep_test_002"

@pytest.mark.asyncio
async def test_search_negative(es_service):
    request = SearchRequest(query="АБВГДЕЖЗНЕІСНУЄ", page=1, page_size=10)
    response = await es_service.search(request)

    assert response.total == 0
    assert len(response.hits) == 0

@pytest.mark.asyncio
async def test_highlighting(es_service):
    episode = {
        "episode_id": "ep_test_003",
        "show_title": "Tech Talk",
        "title": "Elasticsearch Guide",
        "description": "Learn Elasticsearch from scratch.",
        "transcript": "Full-text search engines...",
        "topics": ["search"],
        "year": 2024,

        "duration_sec": 1500,
        "published": "2024-03-01"
    }
    await es_service.index_episode(episode)
    await es_service.client.indices.refresh(index=es_service.index)

    request = SearchRequest(query="Elasticsearch", page=1, page_size=10)
    response = await es_service.search(request)

    assert response.total >= 1
    highlights = response.hits[0].highlights
    assert "title" in highlights
    assert any("<em>" in h for h in highlights["title"])

@pytest.mark.asyncio
async def test_facets(es_service):
    await es_service.index_episode({
        "episode_id": "ep_test_004",
        "title": "Podcast One",
        "topics": ["science"],
        "year": 2023,
        "published": "2023-01-01"
    })
    await es_service.index_episode({
        "episode_id": "ep_test_005",
        "title": "Podcast Two",
        "topics": ["tech"],
        "year": 2024,
        "published": "2024-01-01"
    })
    await es_service.client.indices.refresh(index=es_service.index)

    request = SearchRequest(query="Podcast", page=1, page_size=10)
    response = await es_service.search(request)

    assert "topics" in response.facets
    assert "science" in response.facets["topics"]
    assert "tech" in response.facets["topics"]

@pytest.mark.asyncio
async def test_suggest(es_service):
    await es_service.index_episode({
        "episode_id": "ep_test_006",
        "title": "Machine Learning Basics",
        "published": "2024-01-01"
    })
    await es_service.client.indices.refresh(index=es_service.index)

    suggestions = await es_service.suggest("mach", field="title")
    assert len(suggestions) > 0
    assert any("Machine Learning Basics" in s.text for s in suggestions)