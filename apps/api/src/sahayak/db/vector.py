"""The embedding column: a pgvector ``vector`` on Postgres, a JSON list everywhere else.

SQLite (development and tests) has no vector type, so there the numbers are kept as JSON and
compared in Python. On Postgres a value travels as text and is cast to ``vector`` inside the
statement, so the database driver needs no codec for a type it has never heard of.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy import JSON, Text, cast, type_coerce
from sqlalchemy.types import UserDefinedType

# Every vector in the database has this many numbers. A column has one fixed size, so changing
# it means a migration and re-embedding everything.
EMBEDDING_DIM = 768


def to_vector_text(values: Sequence[float]) -> str:
    """The text form pgvector reads: [0.1,0.2,...]."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class PgVector(UserDefinedType):  # type: ignore[type-arg]
    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **kw: Any) -> str:
        return f"vector({self.dimensions})"

    def bind_processor(self, dialect: Any) -> Callable[[Any], Any]:
        def process(value: Sequence[float] | None) -> str | None:
            return None if value is None else to_vector_text(value)

        return process

    def result_processor(self, dialect: Any, coltype: Any) -> Callable[[Any], Any]:
        def process(value: Any) -> list[float] | None:
            if value is None:
                return None
            return json.loads(value) if isinstance(value, str) else [float(v) for v in value]

        return process

    def bind_expression(self, bindvalue: Any) -> Any:
        return cast(cast(bindvalue, Text), self)

    def column_expression(self, column: Any) -> Any:
        return type_coerce(cast(column, Text), self)


Embedding = JSON().with_variant(PgVector(EMBEDDING_DIM), "postgresql")
