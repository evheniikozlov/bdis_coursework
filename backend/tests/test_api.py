"""Інтеграційні тести API на стабах."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_health(client):
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["stubs"] is True


@pytest.mark.asyncio
async def test_create_and_get_episode(client, sample_episode):
    # Create
    resp = await client.post("/api/episodes", json=sample_episode)
    assert resp.status_code == 201
    data = resp.json()
    assert data["episode_id"] == sample_episode["episode_id"]

    # Get
    resp = await client.get(f"/api/episodes/{sample_episode['episode_id']}")
    assert resp.status_code == 200
    assert resp.json()["title"] == sample_episode["title"]


@pytest.mark.asyncio
async def test_get_episode_not_found(client):
    resp = await client.get("/api/episodes/nonexistent")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_list_episodes(client, sample_episode):
    await client.post("/api/episodes", json=sample_episode)
    resp = await client.get("/api/episodes")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] >= 1
    assert len(data["items"]) >= 1


@pytest.mark.asyncio
async def test_search(client, sample_episode):
    await client.post("/api/episodes", json=sample_episode)
    resp = await client.post("/api/search", json={"query": "machine learning"})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_search_negative(client):
    resp = await client.post(
        "/api/search",
        json={"query": "xyznonexistentkeyword12345"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 0


@pytest.mark.asyncio
async def test_stats(client):
    resp = await client.get("/api/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert "total_records" in data
    assert "cache" in data


@pytest.mark.asyncio
async def test_generator_speed(client):
    resp = await client.post("/api/generator/speed", json={"speed": 500})
    assert resp.status_code == 200
    assert resp.json()["speed"] == 500

    resp = await client.get("/api/generator/speed")
    assert resp.status_code == 200
    assert resp.json()["speed"] == 500


@pytest.mark.asyncio
async def test_aggregations(client, sample_episode):
    await client.post("/api/episodes", json=sample_episode)
    resp = await client.get("/api/aggregations/topics")
    assert resp.status_code == 200
