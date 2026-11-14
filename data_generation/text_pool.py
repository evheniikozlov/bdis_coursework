"""
In-memory text pool loaded from text_pool.jsonl.

Used by generate_corpus.py to assemble realistic podcast transcriptions
from pre-classified Wikipedia text chunks.
"""

from __future__ import annotations

import json
import logging
import random

log = logging.getLogger(__name__)


class TextPool:
    """Loads text_pool.jsonl into RAM, indexed by topic.

    Provides fast random access to text chunks for transcript assembly.
    Falls back to the "general" bucket when a specific topic runs low.
    """

    def __init__(self, path: str) -> None:
        self._chunks: dict[str, list[str]] = {}
        self._load(path)

    def _load(self, path: str) -> None:
        """Load all chunks from JSONL, grouped by topic."""
        total = 0
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                record = json.loads(line)
                topic = record["topic"]
                text = record["text"]
                if topic not in self._chunks:
                    self._chunks[topic] = []
                self._chunks[topic].append(text)
                total += 1

        log.info("TextPool loaded: %d chunks across %d topics", total, len(self._chunks))
        for topic, chunks in sorted(self._chunks.items()):
            log.info("  %-12s %6d chunks", topic, len(chunks))

    @property
    def topics(self) -> list[str]:
        """Available topic keys."""
        return list(self._chunks.keys())

    def topic_size(self, topic: str) -> int:
        """Number of chunks available for a topic."""
        return len(self._chunks.get(topic, []))

    def get_chunks(self, topic: str, n: int, rng: random.Random) -> list[str]:
        """Return *n* random chunks for the given topic.

        If the requested topic has fewer than *n* chunks, pads with
        chunks from the "general" bucket. If "general" is also empty,
        returns whatever is available.
        """
        pool = list(self._chunks.get(topic, []))
        general = self._chunks.get("general", [])

        # If topic pool is too small, supplement with general
        if len(pool) < n and general:
            needed = n - len(pool)
            pool.extend(rng.sample(general, k=min(needed, len(general))))

        if not pool:
            return []

        # Sample with replacement if pool is smaller than n
        if len(pool) < n:
            return [rng.choice(pool) for _ in range(n)]

        return rng.sample(pool, k=n)
