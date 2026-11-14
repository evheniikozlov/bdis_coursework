"""Shared test fixtures."""

from __future__ import annotations

import os

import pytest
from httpx import ASGITransport, AsyncClient

# Force stubs for tests
os.environ["USE_STUBS"] = "true"


@pytest.fixture
async def client():
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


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
        "language": "en",
    }
