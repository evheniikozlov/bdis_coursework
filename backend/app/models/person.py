from __future__ import annotations

from pydantic import BaseModel


class Person(BaseModel):
    person_id: str
    name: str


class PersonDetail(Person):
    """Профіль людини з інформацією про появи."""

    hosted_shows: list[dict] = []  # [{show_id, show_title}]
    guest_appearances: list[dict] = []  # [{episode_id, title, show_title, published}]
    total_appearances: int = 0
