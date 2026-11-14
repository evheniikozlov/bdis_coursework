from __future__ import annotations

from pydantic import BaseModel


class Show(BaseModel):
    show_id: str
    show_title: str
    topics: list[str]
    host_ids: list[str]


class ShowDetail(Show):
    """Деталі подкасту з інформацією про епізоди."""

    host_names: list[str] = []
    episode_count: int = 0
    recent_episodes: list[dict] = []  # [{episode_id, title, published, duration_sec}]
