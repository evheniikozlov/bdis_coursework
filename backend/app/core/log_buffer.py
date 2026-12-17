"""Кільцевий буфер логів у пам'яті + розсилка підписникам SSE.

RingBufferHandler — звичайний logging.Handler (підключається через
logging.yaml). Усі екземпляри пишуть в один спільний LogBuffer, тож буфер
переживає повторне конфігурування логування.

Потокобезпечність: emit() може викликатися з будь-якого потоку (драйвери
БД, uvicorn), тому запис у deque — під lock, а доставка в asyncio.Queue
підписника — через loop.call_soon_threadsafe. Якщо черга підписника
переповнена (повільний клієнт), запис для нього відкидається.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any

DEFAULT_CAPACITY = 5000
SUBSCRIBER_QUEUE_SIZE = 1000

_formatter = logging.Formatter()


@dataclass(eq=False)
class Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    min_level: int = logging.NOTSET
    dropped: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class LogBuffer:
    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self._records: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._subs: set[Subscriber] = set()
        self._seq = itertools.count(1)

    @property
    def capacity(self) -> int:
        return self._records.maxlen or 0

    def resize(self, capacity: int) -> None:
        with self._lock:
            if capacity != self._records.maxlen:
                self._records = deque(self._records, maxlen=capacity)

    def append(self, item: dict[str, Any], levelno: int) -> None:
        with self._lock:
            item["seq"] = next(self._seq)
            self._records.append(item)
            subs = list(self._subs)
        for sub in subs:
            if levelno < sub.min_level:
                continue
            try:
                sub.loop.call_soon_threadsafe(self._deliver, sub, item)
            except RuntimeError:  # loop закритий
                self.unsubscribe(sub)

    @staticmethod
    def _deliver(sub: Subscriber, item: dict[str, Any]) -> None:
        try:
            sub.queue.put_nowait(item)
        except asyncio.QueueFull:
            sub.dropped += 1

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._records)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def subscribe(self, min_level: int = logging.NOTSET, maxsize: int = SUBSCRIBER_QUEUE_SIZE) -> Subscriber:
        sub = Subscriber(loop=asyncio.get_running_loop(), queue=asyncio.Queue(maxsize=maxsize), min_level=min_level)
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    @property
    def subscribers(self) -> int:
        return len(self._subs)


# Єдиний буфер процесу
log_buffer = LogBuffer()


def record_to_dict(record: logging.LogRecord) -> dict[str, Any]:
    msg = record.getMessage()
    if record.exc_info:
        try:
            msg = f"{msg}\n{_formatter.formatException(record.exc_info)}"
        except Exception:
            pass
    return {
        "ts": round(record.created, 3),
        "level": record.levelname,
        "logger": record.name,
        "message": msg,
    }


class RingBufferHandler(logging.Handler):
    """Handler для logging.yaml: `class: app.core.log_buffer.RingBufferHandler`."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY, level: int | str = logging.NOTSET) -> None:
        super().__init__(level)
        log_buffer.resize(capacity)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            log_buffer.append(record_to_dict(record), record.levelno)
        except Exception:  # логування ніколи не повинно ламати застосунок
            self.handleError(record)
