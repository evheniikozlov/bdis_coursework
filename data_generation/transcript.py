"""
Podcast transcript assembler.

Takes text chunks (from TextPool) and wraps them in a speaker-labeled
dialogue format that resembles a real podcast transcription.
"""

from __future__ import annotations

import random

from config import (
    TOPICS,
    TRANSCRIPT_INTROS,
    TRANSCRIPT_OUTROS,
    TRANSCRIPT_TRANSITIONS_GENERIC,
    TRANSCRIPT_TRANSITIONS_KEYWORD,
)


def make_transcript(
    show_title: str,
    host_names: list[str],
    guest_names: list[str],
    topic_keys: list[str],
    chunks: list[str],
    rng: random.Random,
) -> str:
    """Assemble a podcast transcript from text chunks.

    Structure:
        [Host]: Intro greeting + topic mention
        For each chunk:
            [Transition by Host]
            [Guest/Host speaks the chunk content]
        [Host]: Outro

    Returns a multi-line string with speaker labels, typically 3000-8000 words.
    """
    if not chunks:
        return ""

    primary_host = host_names[0] if host_names else "Host"
    # Collect all speakers (guests, and secondary hosts if any)
    speakers = list(guest_names) if guest_names else [primary_host]
    if len(host_names) > 1:
        speakers.append(host_names[1])

    keywords = [kw for t in topic_keys for kw in TOPICS.get(t, [])]
    if not keywords:
        keywords = ["the topic"]

    parts: list[str] = []

    # --- Intro ---
    intro_template = rng.choice(TRANSCRIPT_INTROS)
    intro = intro_template.format(
        show=show_title,
        host=primary_host,
        guest=speakers[0],
        kw=rng.choice(keywords),
    )
    parts.append(f"[{primary_host}]: {intro}")
    parts.append("")

    # --- Content chunks with transitions ---
    for i, chunk in enumerate(chunks):
        # Pick speaker for this chunk (round-robin across guests/speakers)
        speaker = speakers[i % len(speakers)]

        # Add a host transition before each chunk (except the first)
        if i > 0:
            if rng.random() < 0.30 and keywords:
                # Keyword-based transition
                tmpl = rng.choice(TRANSCRIPT_TRANSITIONS_KEYWORD)
                transition = tmpl.format(kw=rng.choice(keywords))
            else:
                # Generic transition
                transition = rng.choice(TRANSCRIPT_TRANSITIONS_GENERIC)

            parts.append(f"[{primary_host}]: {transition}")
            parts.append("")

        # Speaker delivers the chunk content
        parts.append(f"[{speaker}]: {chunk}")
        parts.append("")

    # --- Outro ---
    outro_template = rng.choice(TRANSCRIPT_OUTROS)
    outro = outro_template.format(
        show=show_title,
        host=primary_host,
        guest=speakers[0],
    )
    parts.append(f"[{primary_host}]: {outro}")

    return "\n".join(parts)


def transcript_word_count(transcript: str) -> int:
    """Count words in a transcript string."""
    return len(transcript.split())


def transcript_speaker_turns(transcript: str) -> int:
    """Count speaker turns (lines starting with [Name]:)."""
    return sum(1 for line in transcript.split("\n") if line.startswith("["))
