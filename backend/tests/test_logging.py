"""Логування: конфіг з YAML, кільцевий буфер, пошук, зміна рівня в рантаймі, SSE."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

from app.core.log_buffer import RingBufferHandler, log_buffer
from app.core.logging_config import configured_from, setup_logging


def test_config_loaded_from_yaml():
    setup_logging()
    src = configured_from()
    assert src and src.endswith("logging.yaml")
    root = logging.getLogger()
    assert any(isinstance(h, RingBufferHandler) for h in root.handlers)
    assert logging.getLogger("uvicorn.access").level == logging.WARNING


async def test_ring_buffer_and_search(client):
    marker = uuid.uuid4().hex
    logging.getLogger("app.test").warning("Пошук у логах %s", marker)
    logging.getLogger("app.test").info("інший запис %s", marker)
    resp = await client.get(f"/api/logs?q={marker.upper()}")
    items = resp.json()
    assert resp.status_code == 200
    assert len(items) == 2
    assert set(items[0]) >= {"ts", "level", "logger", "message"}
    # фільтр мінімального рівня
    items = (await client.get(f"/api/logs?q={marker}&level=WARNING")).json()
    assert [i["level"] for i in items] == ["WARNING"]
    # фільтр за префіксом логера
    assert (await client.get(f"/api/logs?q={marker}&logger=app.other")).json() == []
    assert len((await client.get(f"/api/logs?q={marker}&logger=app.te")).json()) == 2
    # limit і порядок "новіші — останні"
    items = (await client.get(f"/api/logs?q={marker}&limit=1")).json()
    assert items[0]["message"].startswith("інший запис")


async def test_ring_buffer_capacity():
    assert log_buffer.capacity == 5000


async def test_level_change_at_runtime(client):
    resp = await client.get("/api/logs/level")
    data = resp.json()
    assert data["root"] in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
    assert "app.loader" in data["loggers"]
    old_root = data["root"]

    marker = uuid.uuid4().hex
    resp = await client.put("/api/logs/level", json={"level": "DEBUG", "logger": "app.loader"})
    assert resp.status_code == 200
    assert resp.json()["loggers"]["app.loader"] == "DEBUG"
    logging.getLogger("app.loader").debug("debug-запис %s", marker)
    assert len((await client.get(f"/api/logs?q={marker}")).json()) == 1

    resp = await client.put("/api/logs/level", json={"level": "ERROR", "logger": None})
    assert resp.json()["root"] == "ERROR"
    logging.getLogger("app.something").warning("не має потрапити %s", marker)
    assert len((await client.get(f"/api/logs?q={marker}")).json()) == 1

    # повернути як було
    await client.put("/api/logs/level", json={"level": old_root})
    await client.put("/api/logs/level", json={"level": "INFO", "logger": "app.loader"})
    resp = await client.put("/api/logs/level", json={"level": "VERBOSE"})
    assert resp.status_code == 422


async def test_sse_stream_delivers_new_records():
    from app.routers.logs import stream_logs

    class FakeRequest:
        async def is_disconnected(self):
            return False

    resp = await stream_logs(FakeRequest(), level="INFO")
    it = resp.body_iterator
    first = await it.__anext__()
    assert first.startswith("retry:")
    marker = uuid.uuid4().hex
    logging.getLogger("app.test").debug("не має бути в стрімі %s", marker)
    logging.getLogger("app.test").warning("стрім %s", marker)
    chunk = await asyncio.wait_for(it.__anext__(), 2)
    assert chunk.startswith("event: log\n")
    data = json.loads(chunk.split("data: ", 1)[1])
    assert data["message"] == f"стрім {marker}" and data["level"] == "WARNING"
    subs_before = log_buffer.subscribers
    await it.aclose()
    assert log_buffer.subscribers == subs_before - 1


async def test_thread_safe_emit():
    """emit з іншого потоку доставляється в чергу підписника через call_soon_threadsafe."""
    sub = log_buffer.subscribe()
    marker = uuid.uuid4().hex
    await asyncio.to_thread(logging.getLogger("app.thread").warning, "з потоку %s", marker)
    item = await asyncio.wait_for(sub.queue.get(), 2)
    while marker not in item["message"]:
        item = await asyncio.wait_for(sub.queue.get(), 2)
    log_buffer.unsubscribe(sub)


async def test_slow_subscriber_drops_instead_of_blocking():
    sub = log_buffer.subscribe(maxsize=2)
    for i in range(10):
        logging.getLogger("app.flood").warning("flood %d", i)
    await asyncio.sleep(0.05)
    assert sub.queue.qsize() == 2 and sub.dropped >= 8
    log_buffer.unsubscribe(sub)
