#!/usr/bin/env python3
"""
Build a topical text pool from an English Wikipedia XML dump.

The output file (text_pool.jsonl) is consumed by generate_corpus.py to produce
realistic podcast transcriptions.

Usage:
    # 1. Download the dump (one-time, ~22 GB):
    #    https://dumps.wikimedia.org/enwiki/latest/enwiki-latest-pages-articles.xml.bz2
    #
    # 2. Build the pool:
    python build_text_pool.py \\
        --dump-path enwiki-latest-pages-articles.xml.bz2 \\
        --out text_pool.jsonl \\
        --max-articles 300000

Dependencies: Python 3.10+ stdlib only (bz2, xml, re, json).
"""

from __future__ import annotations

import argparse
import bz2
import json
import logging
import re
import sys
import xml.etree.ElementTree as ET
from typing import Iterator

from config import TOPIC_CLASSIFICATION_KEYWORDS

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Wiki markup cleaning
# ---------------------------------------------------------------------------

# Pre-compiled regexes for speed
_RE_COMMENT   = re.compile(r"<!--.*?-->", re.S)
_RE_REF       = re.compile(r"<ref[^>]*>.*?</ref>", re.S)
_RE_REF_SELF  = re.compile(r"<ref[^/]*/\s*>")
_RE_TAG       = re.compile(r"<[^>]+>")
_RE_TEMPLATE  = re.compile(r"\{\{[^{}]*\}\}")  # innermost templates
_RE_TABLE     = re.compile(r"\{\|.*?\|\}", re.S)
_RE_FILE      = re.compile(r"\[\[(File|Image|Category):[^\]]*\]\]", re.I)
_RE_LINK      = re.compile(r"\[\[([^|\]]*\|)?([^\]]+)\]\]")
_RE_EXT_LINK  = re.compile(r"\[https?://[^\]]*\]")
_RE_BOLD_ITAL = re.compile(r"'{2,5}")
_RE_HEADING   = re.compile(r"^=+\s*(.*?)\s*=+$", re.M)
_RE_LIST_ITEM = re.compile(r"^[*#:;]+\s*", re.M)
_RE_MULTI_NL  = re.compile(r"\n{3,}")
_RE_MULTI_SP  = re.compile(r" {2,}")


def strip_wiki_markup(text: str) -> str:
    """Remove MediaWiki markup and return plain-ish text.

    Not perfect (nested templates may leave fragments) but good enough
    for generating podcast transcript filler.
    """
    # Remove comments and references first
    text = _RE_COMMENT.sub("", text)
    text = _RE_REF.sub("", text)
    text = _RE_REF_SELF.sub("", text)

    # Remove tables
    text = _RE_TABLE.sub("", text)

    # Peel nested templates (up to 5 levels deep)
    for _ in range(5):
        text, n = _RE_TEMPLATE.subn("", text)
        if n == 0:
            break

    # Remove file/image/category links
    text = _RE_FILE.sub("", text)

    # Convert [[Target|Label]] -> Label,  [[Target]] -> Target
    text = _RE_LINK.sub(r"\2", text)

    # Remove external links
    text = _RE_EXT_LINK.sub("", text)

    # Remove remaining HTML tags
    text = _RE_TAG.sub("", text)

    # Remove bold/italic markers
    text = _RE_BOLD_ITAL.sub("", text)

    # Convert headings to plain text
    text = _RE_HEADING.sub(r"\1", text)

    # Remove list/indent markers
    text = _RE_LIST_ITEM.sub("", text)

    # Clean up whitespace
    text = _RE_MULTI_NL.sub("\n\n", text)
    text = _RE_MULTI_SP.sub(" ", text)

    return text.strip()


# ---------------------------------------------------------------------------
# Topic classification
# ---------------------------------------------------------------------------

def classify_article(title: str, text_start: str) -> str:
    """Classify an article into a topic bucket.

    Uses the article title and the first ~500 characters of text.
    Returns a topic key or "general".
    """
    probe = (title + " " + text_start[:500]).lower()

    best_topic = "general"
    best_score = 0

    for topic, keywords in TOPIC_CLASSIFICATION_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in probe)
        if score > best_score:
            best_score = score
            best_topic = topic

    # Require at least 2 keyword matches to avoid false positives
    if best_score < 2:
        return "general"

    return best_topic


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def chunk_text(text: str, min_words: int, max_words: int) -> list[str]:
    """Split text into chunks of min_words..max_words at paragraph boundaries."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]

    chunks: list[str] = []
    current: list[str] = []
    current_wc = 0

    for para in paragraphs:
        para_wc = len(para.split())
        if para_wc < 20:
            # Skip very short paragraphs (likely headings or debris)
            continue

        current.append(para)
        current_wc += para_wc

        if current_wc >= min_words:
            # If we've exceeded max, split and start new chunk
            if current_wc > max_words and len(current) > 1:
                # Put last paragraph back
                overflow = current.pop()
                chunks.append("\n\n".join(current))
                current = [overflow]
                current_wc = len(overflow.split())
            else:
                chunks.append("\n\n".join(current))
                current = []
                current_wc = 0

    # Don't discard the trailing chunk if it's substantial enough
    if current and current_wc >= min_words:
        chunks.append("\n\n".join(current))

    return chunks


# ---------------------------------------------------------------------------
# Wikipedia XML streaming parser
# ---------------------------------------------------------------------------

# MediaWiki XML namespace
_NS = "{http://www.mediawiki.org/xml/export-0.10/}"


def iter_articles(dump_path: str) -> Iterator[tuple[str, str]]:
    """Yield (title, wikitext) for each article in the dump.

    Uses iterparse to keep memory low — clears elements after processing.
    """
    opener = bz2.open if dump_path.endswith(".bz2") else open
    mode = "rt" if not dump_path.endswith(".bz2") else "rb"

    with opener(dump_path, mode) as f:
        context = ET.iterparse(f, events=("end",))

        title = None
        ns = None

        for event, elem in context:
            tag = elem.tag

            if tag == f"{_NS}title":
                title = elem.text or ""
            elif tag == f"{_NS}ns":
                ns = elem.text
            elif tag == f"{_NS}text":
                # Only process main namespace (ns=0) articles
                if ns == "0" and title and elem.text:
                    wikitext = elem.text
                    # Skip redirects, disambiguation, and very short articles
                    if (
                        not wikitext.startswith("#REDIRECT")
                        and "{{disambiguation}}" not in wikitext.lower()
                        and len(wikitext) > 2000
                    ):
                        yield title, wikitext
            elif tag == f"{_NS}page":
                # Free memory after each page
                elem.clear()


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def build_pool(args: argparse.Namespace) -> None:
    """Main pipeline: dump → clean → classify → chunk → write."""
    stats: dict[str, int] = {t: 0 for t in TOPIC_CLASSIFICATION_KEYWORDS}
    stats["general"] = 0
    total_chunks = 0
    articles_processed = 0

    log.info("Starting text pool build from %s", args.dump_path)
    log.info("Chunk size: %d–%d words", args.min_chunk_words, args.max_chunk_words)

    with open(args.out, "w", encoding="utf-8", buffering=1 << 20) as out:
        for title, wikitext in iter_articles(args.dump_path):
            if articles_processed >= args.max_articles:
                log.info("Reached --max-articles limit (%d)", args.max_articles)
                break

            # Clean markup
            plain = strip_wiki_markup(wikitext)
            if len(plain.split()) < args.min_chunk_words:
                continue

            # Classify
            topic = classify_article(title, plain)

            # Chunk
            chunks = chunk_text(plain, args.min_chunk_words, args.max_chunk_words)
            if not chunks:
                continue

            articles_processed += 1

            for chunk in chunks:
                wc = len(chunk.split())
                record = {
                    "topic": topic,
                    "text": chunk,
                    "word_count": wc,
                    "source_title": title,
                }
                out.write(json.dumps(record, ensure_ascii=False))
                out.write("\n")

                stats[topic] += 1
                total_chunks += 1

            if articles_processed % 10_000 == 0:
                log.info(
                    "  Processed %d articles, %d chunks so far",
                    articles_processed, total_chunks,
                )

    log.info("Done! %d articles → %d chunks → %s", articles_processed, total_chunks, args.out)
    log.info("Topic distribution:")
    for topic, count in sorted(stats.items(), key=lambda x: -x[1]):
        log.info("  %-12s %6d chunks (%.1f%%)", topic, count, 100 * count / max(total_chunks, 1))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Build a topical text pool from an English Wikipedia dump",
    )
    ap.add_argument(
        "--dump-path", required=True,
        help="Path to enwiki-latest-pages-articles.xml.bz2",
    )
    ap.add_argument("--out", default="text_pool.jsonl")
    ap.add_argument(
        "--min-chunk-words", type=int, default=300,
        help="Minimum words per chunk (default: 300)",
    )
    ap.add_argument(
        "--max-chunk-words", type=int, default=1000,
        help="Maximum words per chunk (default: 1000)",
    )
    ap.add_argument(
        "--max-articles", type=int, default=300_000,
        help="Stop after processing this many articles (default: 300000)",
    )
    ap.add_argument("--log-file", default=None)
    return ap.parse_args(argv)


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-5s  %(message)s",
        datefmt="%H:%M:%S",
        filename=args.log_file,
    )
    try:
        build_pool(args)
    except (ValueError, OSError) as exc:
        log.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
