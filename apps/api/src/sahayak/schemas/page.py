from __future__ import annotations

from pydantic import BaseModel


class Page[T](BaseModel):
    """One page of a list. ``total`` counts everything that matches, not just this page."""

    items: list[T]
    total: int
    limit: int
    offset: int
