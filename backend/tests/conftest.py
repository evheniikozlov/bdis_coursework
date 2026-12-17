"""Shared test fixtures."""

from __future__ import annotations

import os
import tempfile

import pytest
from httpx import ASGITransport, AsyncClient

# Force stubs for tests; логи тестів — у тимчасовий каталог (не в репозиторій)
os.environ["USE_STUBS"] = "true"
os.environ.setdefault("LOG_DIR", tempfile.mkdtemp(prefix="bdis_test_logs_"))


@pytest.fixture
async def client():
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def stubs():
    """Свіжий набір стабів + провайдер, outbox, commands, queries (ізольовано від app)."""
    from app.application.commands import Commands
    from app.application.ports import StaticProvider
    from app.application.queries import Queries
    from app.loader.outbox import Outbox
    from app.services.stubs import ElasticServiceStub, MongoServiceStub, Neo4jServiceStub, RedisServiceStub

    class Bundle:
        pass

    b = Bundle()
    b.mongo, b.elastic, b.neo4j, b.redis = MongoServiceStub(), ElasticServiceStub(), Neo4jServiceStub(), RedisServiceStub()
    b.provider = StaticProvider(mongo=b.mongo, elastic=b.elastic, neo4j=b.neo4j, redis=b.redis)
    b.outbox = Outbox(b.provider, max_size=1000)
    b.commands = Commands(b.provider, b.outbox)
    b.queries = Queries(b.provider, b.outbox)
    return b


@pytest.fixture
def sample_episode() -> dict:
    return {
        "episode_id": "ep_test_001",
        "show_id": "show_test_001",
        "show_title": "Test Podcast",
        "title": "Test Episode About Machine Learning",
        "description": "This is a test episode about neural networks and deep learning.",
        "topics": ["ml"],
        "host_ids": ["p_00001"],
        "guest_ids": ["p_00002"],
        "guest_names": ["Test Guest"],
        "published": "2024-01-15",
        "year": 2024,
        "duration_sec": 3600,
    }


def make_episode(i: int, **over) -> dict:
    d = {
        "episode_id": f"ep_{i:07d}",
        "show_id": f"show_{i % 7:04d}",
        "show_title": f"Шоу {i % 7}",
        "title": f"Епізод {i} про машинне навчання",
        "description": f"Опис епізоду {i}: нейронні мережі та історія науки.",
        "topics": ["ml"],
        "host_ids": ["p_00001"],
        "host_names": ["Ведучий"],
        "guest_ids": [f"p_{100 + i % 13:05d}"],
        "guest_names": [f"Гість {i % 13}"],
        "published": "2024-02-29" if i % 5 == 0 else "2024-07-04",
        "year": 2024,
        "duration_sec": 1800 + i,
        "transcript": "Текст транскрипції " * 200,
    }
    d.update(over)
    return d


@pytest.fixture
def corpus_file(tmp_path):
    """Невеликий JSONL-корпус на 57 рядків."""
    import json

    p = tmp_path / "corpus.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for i in range(57):
            f.write(json.dumps(make_episode(i), ensure_ascii=False) + "\n")
    return p
