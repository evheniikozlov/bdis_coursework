from __future__ import annotations

from pydantic import BaseModel


class Person(BaseModel):
    person_id: str
    name: str


class PersonDetail(Person):
    """Профіль людини з інформацією про появи."""

    hosted_shows: list[dict] = []  # [{show_id, show_title}]
    # Сторінка появ (нещодавно додані першими): у генерованих даних людина має тисячі появ, тож
    # список віддається порціями appearances_limit, починаючи з appearances_offset.
    guest_appearances: list[dict] = []  # [{episode_id, title, show_title, published}]
    total_appearances: int = 0  # усі появи (не лише ця сторінка)
    appearances_by_show: list[dict] = []  # [{show_id, show_title, count}] по ВСІХ появах; лише для offset=0
    appearances_offset: int = 0
    appearances_limit: int = 0
