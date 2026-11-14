"""
Variable-schema enrichment for podcast episodes.

Adds conditional and optional fields to each episode document based on
show profiles, format, topic, and correlated probabilities. This makes
the document schema heterogeneous — justifying MongoDB over PostgreSQL.
"""

from __future__ import annotations

import random
import string
from typing import Any

from config import (
    CHAPTER_TITLES_GENERIC,
    FIELD_PROBABILITIES,
    FILM_DIRECTORS,
    FILM_TITLES,
    FORMAT_WEIGHTS,
    FUNDING_ROUNDS,
    HISTORICAL_ERAS,
    LIVE_PLATFORMS,
    ML_GITHUB_ORGS,
    ML_REPO_NAMES,
    PROMO_CODE_PREFIXES,
    RATING_SOURCES,
    SCIENCE_JOURNALS,
    SOCIAL_MEDIA_PLATFORMS,
    SPONSOR_POOL,
    STARTUP_COMPANIES,
    TOPICS,
    VIDEO_PLATFORMS,
    VIDEO_RESOLUTIONS,
)


# ---------------------------------------------------------------------------
# Show profile generation (called once per show at setup time)
# ---------------------------------------------------------------------------

def make_show_profile(rng: random.Random) -> dict[str, Any]:
    """Generate a persistent profile for a show.

    This profile determines which optional fields its episodes tend to have,
    ensuring consistency within a show (e.g., a show either uses seasons or not).
    """
    fmt_keys = list(FORMAT_WEIGHTS.keys())
    fmt_weights = list(FORMAT_WEIGHTS.values())

    # Pick a default format for this show
    default_format = rng.choices(fmt_keys, weights=fmt_weights)[0]

    # Decide which social platforms this show uses (0-4)
    n_social = rng.randint(0, 4)
    social_platforms = rng.sample(SOCIAL_MEDIA_PLATFORMS, k=n_social) if n_social else []

    return {
        "has_seasons":    rng.random() < 0.60,
        "default_format": default_format,
        "has_sponsors":   rng.random() < 0.40,
        "social_platforms": social_platforms,
        "popularity":     rng.uniform(0.2, 1.0),  # affects rating count
    }


# ---------------------------------------------------------------------------
# Helper generators for each optional field
# ---------------------------------------------------------------------------

def _random_id(rng: random.Random, length: int = 11) -> str:
    """Generate a YouTube-like random ID."""
    chars = string.ascii_letters + string.digits + "-_"
    return "".join(rng.choice(chars) for _ in range(length))


def _make_video_meta(rng: random.Random) -> dict[str, str]:
    platform = rng.choice(VIDEO_PLATFORMS)
    return {
        "platform": platform,
        "resolution": rng.choice(VIDEO_RESOLUTIONS),
        "url": f"https://youtube.com/watch?v={_random_id(rng)}" if platform == "YouTube"
               else f"https://{platform.lower()}.com/{_random_id(rng)}",
    }


def _make_live_meta(rng: random.Random) -> dict[str, Any]:
    return {
        "platform": rng.choice(LIVE_PLATFORMS),
        "viewer_peak": int(rng.lognormvariate(7, 1.5)),  # median ~1100, range 50-50k
        "chat_messages": rng.randint(50, 15000),
        "recording_available": rng.random() < 0.70,
    }


def _make_chapters(
    duration_sec: int,
    topic_keys: list[str],
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Generate chapter markers with monotonically increasing timestamps."""
    keywords = [kw for t in topic_keys for kw in TOPICS.get(t, [])]

    # 3-8 middle chapters + intro + outro
    n_middle = rng.randint(3, 8)
    chapter_titles = ["Intro"]

    # Pick middle chapter titles: mix of generic and keyword-based
    generic_picks = rng.sample(
        CHAPTER_TITLES_GENERIC,
        k=min(n_middle, len(CHAPTER_TITLES_GENERIC)),
    )
    for title in generic_picks[:n_middle]:
        if rng.random() < 0.4 and keywords:
            chapter_titles.append(f"{title}: {rng.choice(keywords).title()}")
        else:
            chapter_titles.append(title)

    chapter_titles.append("Wrap-Up")

    # Distribute timestamps proportionally across duration
    n_total = len(chapter_titles)
    chapters = []
    for i, title in enumerate(chapter_titles):
        start_sec = int(duration_sec * i / n_total)
        chapters.append({"start_sec": start_sec, "title": title})

    return chapters


def _make_sponsors(rng: random.Random) -> list[dict[str, str]]:
    n = rng.choices([1, 2, 3], weights=[50, 35, 15])[0]
    sponsors = rng.sample(SPONSOR_POOL, k=min(n, len(SPONSOR_POOL)))
    result = []
    for s in sponsors:
        prefix = rng.choice(PROMO_CODE_PREFIXES)
        code = f"{prefix}{rng.randint(10, 99)}"
        result.append({
            "name": s["name"],
            "url": s["url"],
            "promo_code": code,
        })
    return result


def _make_ratings(popularity: float, rng: random.Random) -> dict[str, Any]:
    score = round(max(1.0, min(5.0, rng.gauss(4.0, 0.5))), 1)
    # Popular shows get more ratings
    base_count = int(rng.lognormvariate(4, 1.2))
    count = max(1, int(base_count * popularity * 2))
    return {
        "score": score,
        "count": count,
        "source": rng.choice(RATING_SOURCES),
    }


def _make_social_media(
    platforms: list[str],
    show_id: str,
    rng: random.Random,
) -> dict[str, str]:
    """Generate social media links for a subset of show's platforms."""
    # Episode might not mention all platforms
    n = rng.randint(1, len(platforms))
    selected = rng.sample(platforms, k=n)
    result = {}
    for platform in selected:
        handle = f"show_{show_id.replace('show_', '')}"
        if platform == "twitter":
            result["twitter"] = f"https://twitter.com/{handle}"
        elif platform == "instagram":
            result["instagram"] = f"https://instagram.com/{handle}"
        elif platform == "reddit":
            result["reddit"] = f"https://reddit.com/r/{handle}"
        elif platform == "tiktok":
            result["tiktok"] = f"https://tiktok.com/@{handle}"
        elif platform == "youtube":
            result["youtube"] = f"https://youtube.com/@{handle}"
        elif platform == "linkedin":
            result["linkedin"] = f"https://linkedin.com/company/{handle}"
        elif platform == "facebook":
            result["facebook"] = f"https://facebook.com/{handle}"
        elif platform == "mastodon":
            result["mastodon"] = f"https://mastodon.social/@{handle}"
    return result


def _make_show_notes(topic_keys: list[str], rng: random.Random) -> str:
    """Generate a short show-notes string with links."""
    keywords = [kw for t in topic_keys for kw in TOPICS.get(t, [])]
    kw = rng.choice(keywords) if keywords else "the topic"

    notes_templates = [
        f"Links from this episode: Check out our deep dive on {kw} at the blog.",
        f"Resources mentioned: {kw} overview, guest's latest work, recommended reading list.",
        f"Show notes: We discussed {kw} in depth. See timestamps above for navigation.",
        f"Episode links: {kw} reference guide, related episodes, sponsor offers below.",
        f"Further reading on {kw}. Full transcript available on our website.",
    ]
    return rng.choice(notes_templates)


def _make_location(is_live: bool, rng: random.Random) -> dict[str, str]:
    cities = [
        ("New York", "Studio 1A"), ("London", "Podcast House"),
        ("San Francisco", "TechHub"), ("Los Angeles", "Sunset Studio"),
        ("Berlin", "Betahaus"), ("Toronto", "MaRS Centre"),
        ("Austin", "Capital Factory"), ("Amsterdam", "B.Amsterdam"),
        ("Tokyo", "WeWork Ginza"), ("Sydney", "Fishburners"),
    ]
    if is_live:
        venues = [
            ("New York", "Town Hall"), ("London", "Barbican Centre"),
            ("San Francisco", "Herbst Theatre"), ("Austin", "SXSW"),
            ("Los Angeles", "The Wiltern"), ("Chicago", "Navy Pier"),
        ]
        city, venue = rng.choice(venues)
    else:
        city, venue = rng.choice(cities)
    return {"city": city, "venue": venue}


# ---------------------------------------------------------------------------
# Topic-specific enrichment
# ---------------------------------------------------------------------------

def _make_paper_references(rng: random.Random) -> list[dict[str, str]]:
    n = rng.randint(1, 4)
    refs = []
    for _ in range(n):
        doi = f"10.{rng.randint(1000, 9999)}/{_random_id(rng, 8).lower()}"
        journal = rng.choice(SCIENCE_JOURNALS)
        refs.append({"doi": doi, "journal": journal})
    return refs


def _make_github_links(rng: random.Random) -> list[str]:
    n = rng.randint(1, 3)
    links = []
    for _ in range(n):
        org = rng.choice(ML_GITHUB_ORGS)
        repo = rng.choice(ML_REPO_NAMES)
        links.append(f"https://github.com/{org}/{repo}")
    return links


def _make_funding_mentioned(rng: random.Random) -> dict[str, Any]:
    company = rng.choice(STARTUP_COMPANIES)
    round_name = rng.choice(FUNDING_ROUNDS)
    # Realistic funding amounts per round
    amount_ranges = {
        "Pre-Seed": (100_000, 1_000_000),
        "Seed":     (500_000, 5_000_000),
        "Series A": (5_000_000, 25_000_000),
        "Series B": (15_000_000, 80_000_000),
        "Series C": (50_000_000, 250_000_000),
        "Series D": (100_000_000, 500_000_000),
    }
    lo, hi = amount_ranges[round_name]
    amount = rng.randint(lo // 100_000, hi // 100_000) * 100_000
    return {
        "company": company,
        "round": round_name,
        "amount_usd": amount,
    }


def _make_films_discussed(rng: random.Random) -> list[dict[str, Any]]:
    n = rng.randint(1, 4)
    films = []
    titles_picked = rng.sample(FILM_TITLES, k=min(n, len(FILM_TITLES)))
    for title in titles_picked:
        films.append({
            "title": title,
            "year": rng.randint(2018, 2026),
            "director": rng.choice(FILM_DIRECTORS),
        })
    return films


def _make_historical_period(rng: random.Random) -> dict[str, Any]:
    era = rng.choice(HISTORICAL_ERAS)
    return {
        "start_year": era["start_year"],
        "end_year": era["end_year"],
        "era": era["era"],
    }


# ---------------------------------------------------------------------------
# Main enrichment function
# ---------------------------------------------------------------------------

def enrich_episode(
    episode: dict[str, Any],
    show_profile: dict[str, Any],
    season_counter: dict[str, int],
    rng: random.Random,
) -> None:
    """Add variable fields to an episode dict (in-place).

    Args:
        episode: The base episode record.
        show_profile: Persistent show config from make_show_profile().
        season_counter: Mutable dict tracking {show_id: next_episode_number}.
        rng: Seeded random instance.
    """
    show_id = episode["show_id"]
    topics = episode["topics"]
    duration = episode["duration_sec"]

    # --- Format ---
    if rng.random() < 0.80:
        fmt = show_profile["default_format"]
    else:
        fmt_keys = list(FORMAT_WEIGHTS.keys())
        fmt = rng.choice(fmt_keys)

    episode["format"] = fmt

    if fmt == "video":
        episode["video"] = _make_video_meta(rng)
    elif fmt == "live":
        episode["live"] = _make_live_meta(rng)

    # --- Chapters (more likely for longer episodes) ---
    chapter_prob = 0.70 if duration > 3600 else FIELD_PROBABILITIES["chapters"]
    if rng.random() < chapter_prob:
        episode["chapters"] = _make_chapters(duration, topics, rng)

    # --- Sponsors (only if show has sponsors) ---
    if show_profile["has_sponsors"] and rng.random() < FIELD_PROBABILITIES["sponsors"]:
        episode["sponsors"] = _make_sponsors(rng)

    # --- Ratings ---
    if rng.random() < FIELD_PROBABILITIES["ratings"]:
        episode["ratings"] = _make_ratings(show_profile["popularity"], rng)

    # --- Social media (only if show has platforms) ---
    if show_profile["social_platforms"] and rng.random() < FIELD_PROBABILITIES["social_media"]:
        episode["social_media"] = _make_social_media(
            show_profile["social_platforms"], show_id, rng,
        )

    # --- Show notes ---
    if rng.random() < FIELD_PROBABILITIES["show_notes"]:
        episode["show_notes"] = _make_show_notes(topics, rng)

    # --- Explicit content (less likely for science) ---
    explicit_prob = 0.03 if "science" in topics else FIELD_PROBABILITIES["explicit_content"]
    if rng.random() < explicit_prob:
        episode["explicit_content"] = True

    # --- Season info (only if show uses seasons) ---
    if show_profile["has_seasons"]:
        if show_id not in season_counter:
            season_counter[show_id] = 0
        season_counter[show_id] += 1
        ep_num = season_counter[show_id]
        # ~20 episodes per season
        season = (ep_num - 1) // 20 + 1
        episode_in_season = (ep_num - 1) % 20 + 1
        episode["season_info"] = {
            "season": season,
            "episode": episode_in_season,
        }

    # --- Location (more likely for live format) ---
    location_prob = 0.60 if fmt == "live" else FIELD_PROBABILITIES["location"]
    if rng.random() < location_prob:
        episode["location"] = _make_location(fmt == "live", rng)

    # --- Topic-specific fields ---
    for topic in topics:
        if topic == "science" and rng.random() < 0.30:
            episode["paper_references"] = _make_paper_references(rng)
        elif topic == "ml" and rng.random() < 0.35:
            episode["github_links"] = _make_github_links(rng)
        elif topic == "startups" and rng.random() < 0.25:
            episode["funding_mentioned"] = _make_funding_mentioned(rng)
        elif topic == "cinema" and rng.random() < 0.40:
            episode["films_discussed"] = _make_films_discussed(rng)
        elif topic == "history" and rng.random() < 0.35:
            episode["historical_period"] = _make_historical_period(rng)
