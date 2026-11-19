#!/usr/bin/env python3
"""
Podcast JSONL corpus generator.

Usage:
    python generate_corpus.py --episodes 50000 --out corpus.jsonl
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Import from shared config
_DIR = Path(__file__).resolve().parent
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

from config import (
    TOPICS,
    FILLER,
    FIRST_NAMES,
    LAST_NAMES,
    MIN_DURATION_SEC,
    MAX_DURATION_SEC,
    MEAN_DURATION_SEC,
    STD_DURATION_SEC,
    PROGRESS_LOG_EVERY,
    SHOW_NAME_PATTERNS,
    SHOW_ADJECTIVES,
    SHOW_NOUNS_BY_TOPIC,
    DESC_OPENINGS,
    DESC_BODY,
    DESC_GUEST,
    DESC_CLOSINGS,
)

# ---------------------------------------------------------------------------
# Title templates (extended for variety)
# ---------------------------------------------------------------------------

TITLE_TEMPLATES: list[str] = [
    "All About {kw}",
    "{kw}: A Deep Dive",
    "How {kw} Really Works",
    "{kw} and {kw2}: What You Need to Know",
    "{kw} Explained",
    "Talking {kw}",
    "The Truth About {kw}",
    "Understanding {kw}",
    "{kw} — Myths vs. Reality",
    "A Practical Guide to {kw}",
    "{kw}: Where to Start",
    "{kw} From the Inside",
    "Why {kw} Changes Everything",
    "The Secrets of {kw}",
    "{kw} vs {kw2}",
    "What's Wrong With {kw}",
    "{kw}: {year} Trends",
    "5 Lessons on {kw}",
    "{kw}: Beginner Mistakes",
    "The Future of {kw}",
    "{kw} in Practice",
    "{kw} Unfiltered",
    "How I Learned {kw}",
    "The Hidden Side of {kw}",
    "{kw}: Listener Q&A",
    "{kw} in {year}: A Retrospective",
    "An Expert Explains {kw}",
    "Honestly About {kw}",
    "{guest} on {kw}",
    "{kw}: From Theory to Practice",
    "The Big Breakdown: {kw} and {kw2}",
    "Beyond the Basics: {kw}",
    "Rethinking {kw}",
    "{kw} and Why It Matters",
    "Inside {kw}: What Nobody Tells You",
    "The {kw} Playbook",
    "Demystifying {kw}",
    "{kw}: Lessons From the Field",
    "Getting Real About {kw}",
    "A Conversation on {kw} and {kw2}",
]

# ---------------------------------------------------------------------------
# Entity generation
# ---------------------------------------------------------------------------


def build_people(n: int, rng: random.Random) -> list[dict[str, str]]:
    """Create a people pool (shared for hosts and guests).

    Each person gets 1-2 topic specializations so guests only
    appear in topically relevant podcasts.
    """
    combos = [f"{f} {l}" for f in FIRST_NAMES for l in LAST_NAMES]
    rng.shuffle(combos)
    topic_keys = list(TOPICS)
    people = []
    for i in range(n):
        n_topics = rng.choices([1, 2], weights=[70, 30])[0]
        person_topics = rng.sample(topic_keys, k=n_topics)
        people.append({
            "person_id": f"p_{i:05d}",
            "name": combos[i % len(combos)],
            "topics": person_topics,
        })
    return people


def _make_show_title(topics: list[str], rng: random.Random) -> str:
    """Generate a show title from topic-aware components."""
    primary = topics[0]
    nouns = SHOW_NOUNS_BY_TOPIC.get(primary, ["Talk"])
    noun = rng.choice(nouns)
    adj = rng.choice(SHOW_ADJECTIVES)
    pattern = rng.choice(SHOW_NAME_PATTERNS)
    return pattern.format(adj=adj, noun=noun)


def build_shows(
    n_shows: int,
    people: list[dict[str, str]],
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Create a show pool with fixed topics and hosts."""
    topic_keys = list(TOPICS)
    shows: list[dict[str, Any]] = []
    for i in range(n_shows):
        topics = [rng.choice(topic_keys)]
        if rng.random() < 0.25:
            topics.append(rng.choice(topic_keys))
        topics = sorted(set(topics))
        hosts = rng.sample(people, k=rng.randint(1, 2))
        shows.append({
            "show_id": f"show_{i:04d}",
            "show_title": _make_show_title(topics, rng),
            "topics": topics,
            "host_ids": [h["person_id"] for h in hosts],
            "host_names": [h["name"] for h in hosts],
        })
    return shows


def _format_template(
    tmpl: str,
    keywords: list[str],
    guest_name: str,
    year: int,
    rng: random.Random,
) -> str:
    """Fill a template with random keywords and fillers."""
    return tmpl.format(
        kw=rng.choice(keywords),
        kw2=rng.choice(keywords),
        fill=rng.choice(FILLER),
        guest=guest_name,
        year=year,
    )


def make_text(
    topics: list[str],
    guest_names: list[str],
    year: int,
    rng: random.Random,
) -> tuple[str, str]:
    """Generate episode title and description.

    Each episode focuses on one primary topic to avoid mixing
    unrelated keywords from different domains.
    """
    primary_topic = rng.choice(topics)
    keywords = TOPICS[primary_topic]
    guest_name = guest_names[0] if guest_names else "a guest"

    def fmt(tmpl: str) -> str:
        return _format_template(tmpl, keywords, guest_name, year, rng)

    title = fmt(rng.choice(TITLE_TEMPLATES))

    parts = [fmt(rng.choice(DESC_OPENINGS))]
    for tmpl in rng.sample(DESC_BODY, k=rng.randint(2, 4)):
        parts.append(fmt(tmpl))
    if guest_names and rng.random() < 0.8:
        parts.append(fmt(rng.choice(DESC_GUEST)))
    parts.append(fmt(rng.choice(DESC_CLOSINGS)))

    return title, " ".join(parts)


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


def make_episode(
    idx: int,
    shows: list[dict[str, Any]],
    people_by_topic: dict[str, list[dict[str, str]]],
    host_ids: set[str],
    start: date,
    span_days: int,
    rng: random.Random,
) -> dict[str, Any]:
    """Generate a single podcast episode."""
    show = rng.choice(shows)
    topics = show["topics"]

    # Guests — only those with matching topic who aren't hosts of this show
    candidates = []
    for t in topics:
        candidates.extend(people_by_topic.get(t, []))
    show_host_ids = set(show["host_ids"])
    seen: set[str] = set()
    unique_candidates = []
    for p in candidates:
        if p["person_id"] not in seen and p["person_id"] not in show_host_ids:
            seen.add(p["person_id"])
            unique_candidates.append(p)

    n_guests = rng.choices([0, 1, 2, 3], weights=[15, 45, 30, 10])[0]
    n_guests = min(n_guests, len(unique_candidates))
    guests = rng.sample(unique_candidates, k=n_guests) if n_guests else []

    published = start + timedelta(days=rng.randint(0, span_days))

    title, desc = make_text(topics, [g["name"] for g in guests], published.year, rng)

    duration = _clamp(
        int(rng.gauss(MEAN_DURATION_SEC, STD_DURATION_SEC)),
        MIN_DURATION_SEC,
        MAX_DURATION_SEC,
    )

    return {
        "episode_id": f"ep_{idx:07d}",
        "show_id": show["show_id"],
        "show_title": show["show_title"],
        "title": title,
        "description": desc,
        "topics": topics,
        "host_ids": show["host_ids"],
        "host_names": show["host_names"],
        "guest_ids": [g["person_id"] for g in guests],
        "guest_names": [g["name"] for g in guests],
        "published": published.isoformat(),
        "year": published.year,
        "duration_sec": duration,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Podcast JSONL corpus generator")
    ap.add_argument("--episodes", type=int, default=50_000)
    ap.add_argument("--shows", type=int, default=200)
    ap.add_argument(
        "--people", type=int, default=800,
        help="people pool size; smaller than episodes -> more graph intersections",
    )
    ap.add_argument("--start-date", default="2023-01-01")
    ap.add_argument(
        "--days", type=int, default=1000,
        help="publication date range from start-date",
    )
    ap.add_argument(
        "--seed", type=int, default=42,
        help="fixed seed -> reproducible corpus",
    )
    ap.add_argument("--out", default="corpus.jsonl")
    ap.add_argument(
        "--text-pool", default=None,
        help="path to text_pool_test.jsonl for transcripts",
    )
    ap.add_argument("--log-file", default=None, help="log file (default: stderr)")
    return ap.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.episodes <= 0:
        raise ValueError(f"--episodes must be > 0, got {args.episodes}")
    if args.shows <= 0:
        raise ValueError(f"--shows must be > 0, got {args.shows}")
    if args.people < args.shows * 2:
        raise ValueError(
            f"--people ({args.people}) too small for {args.shows} shows "
            f"(need at least {args.shows * 2})"
        )
    if args.days <= 0:
        raise ValueError(f"--days must be > 0, got {args.days}")


def generate(args: argparse.Namespace) -> None:
    validate_args(args)

    rng = random.Random(args.seed)
    people = build_people(args.people, rng)
    shows = build_shows(args.shows, people, rng)
    start = date.fromisoformat(args.start_date)

    # Index people by topic for guest selection
    people_by_topic: dict[str, list[dict[str, str]]] = {}
    host_ids: set[str] = set()
    for person in people:
        for t in person["topics"]:
            people_by_topic.setdefault(t, []).append(person)
    for show in shows:
        host_ids.update(show["host_ids"])

    # Enrichment (enrich + transcript)
    from enrich import enrich_episode, make_show_profile

    text_pool = None
    make_transcript_fn = None
    if args.text_pool and os.path.exists(args.text_pool):
        from text_pool import TextPool
        from transcript import make_transcript, transcript_word_count, transcript_speaker_turns
        text_pool = TextPool(args.text_pool)
        make_transcript_fn = make_transcript
        log.info("TextPool loaded from %s", args.text_pool)
    else:
        log.info("TextPool not provided — transcripts will not be generated")

    # Show profiles for enrichment
    show_profiles = {s["show_id"]: make_show_profile(rng) for s in shows}
    season_counter: dict[str, int] = {}

    log.info(
        "Generating %d episodes (%d shows, %d people) -> %s",
        args.episodes, args.shows, args.people, args.out,
    )

    with open(args.out, "w", encoding="utf-8", buffering=1 << 20) as f:
        for i in range(args.episodes):
            ep = make_episode(i, shows, people_by_topic, host_ids, start, args.days, rng)

            # Enrichment: format, chapters, sponsors, ratings, etc.
            enrich_episode(ep, show_profiles[ep["show_id"]], season_counter, rng)

            # Transcript (if text pool available)
            if text_pool is not None and make_transcript_fn is not None:
                primary_topic = ep["topics"][0] if ep["topics"] else "general"
                n_chunks = rng.randint(3, 7)
                chunks = text_pool.get_chunks(primary_topic, n_chunks, rng)
                if chunks:
                    transcript_text = make_transcript_fn(
                        ep["show_title"],
                        ep.get("host_names", []),
                        ep["guest_names"],
                        ep["topics"],
                        chunks,
                        rng,
                    )
                    ep["transcript"] = transcript_text
                    ep["transcript_stats"] = {
                        "word_count": transcript_word_count(transcript_text),
                        "speaker_turns": transcript_speaker_turns(transcript_text),
                    }

            f.write(json.dumps(ep, ensure_ascii=False))
            f.write("\n")

            if (i + 1) % PROGRESS_LOG_EVERY == 0:
                log.info("  %d / %d episodes written", i + 1, args.episodes)

    avg_appearances = args.episodes / args.people
    log.info(
        "Done: %d episodes -> %s  |  ~%.0f appearances per person",
        args.episodes, args.out, avg_appearances,
    )


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-5s  %(message)s",
        datefmt="%H:%M:%S",
        filename=args.log_file,
    )
    try:
        generate(args)
    except (ValueError, OSError) as exc:
        log.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
