from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """The current time as an aware UTC datetime. Naive datetimes are never used."""
    return datetime.now(UTC)
