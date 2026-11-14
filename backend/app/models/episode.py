from __future__ import annotations

from pydantic import BaseModel


class EpisodeCreate(BaseModel):
    """Базова модель для створення епізоду (відповідає JSONL генератору)."""

    episode_id: str
    show_id: str
    show_title: str
    title: str
    description: str
    topics: list[str]
    host_ids: list[str]
    guest_ids: list[str] = []
    guest_names: list[str] = []
    published: str  # ISO date string
    year: int
    duration_sec: int
    language: str


class Episode(EpisodeCreate):
    """Повний документ епізоду з опціональними полями збагачення."""

    # Формат
    format: str | None = None  # audio / video / live
    video: dict | None = None  # {platform, resolution, url}
    live: dict | None = None  # {platform, viewer_peak, chat_messages, recording_available}

    # Контент
    transcript: str | None = None
    transcript_stats: dict | None = None  # {word_count, speaker_turns}
    chapters: list[dict] | None = None  # [{start_sec, title}]

    # Метадані
    sponsors: list[dict] | None = None  # [{name, url, promo_code}]
    ratings: dict | None = None  # {score, count, source}
    social_media: dict | None = None  # {twitter, instagram, ...}
    show_notes: str | None = None
    location: dict | None = None  # {city, venue}
    season_info: dict | None = None  # {season, episode}

    # Тематичне збагачення
    paper_references: list[dict] | None = None  # science: [{doi, journal}]
    github_links: list[str] | None = None  # ml
    funding_mentioned: dict | None = None  # startups: {company, round, amount_usd}
    films_discussed: list[dict] | None = None  # cinema: [{title, year, director}]
    historical_period: dict | None = None  # history: {era, start_year, end_year}

    model_config = {"extra": "allow"}


class EpisodeListItem(BaseModel):
    """Компактна модель для списків."""

    episode_id: str
    show_id: str
    show_title: str
    title: str
    topics: list[str]
    guest_names: list[str] = []
    published: str
    duration_sec: int
    language: str


class EpisodeCard(Episode):
    """Повна картка епізоду для сторінки деталей."""

    pass
