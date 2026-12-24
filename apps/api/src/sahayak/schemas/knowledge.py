from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sahayak.services.knowledge import DocumentRow


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=40_000, description="Markdown or plain text")
    source: str | None = Field(None, max_length=200)

    @field_validator("title", "content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class DocumentPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=160)
    content: str | None = Field(None, min_length=1, max_length=40_000)
    source: str | None = Field(None, max_length=200)

    @field_validator("title", "content")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    source: str | None
    characters: int
    chunks: int
    stale_chunks: int = Field(
        description="Passages search cannot see until POST /knowledge/reindex"
    )
    created_at: datetime
    updated_at: datetime


class ChunkOut(BaseModel):
    position: int
    heading: str | None
    text: str


class DocumentDetail(DocumentOut):
    content: str
    passages: list[ChunkOut]


class SearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    limit: int = Field(4, ge=1, le=10)


class PassageOut(BaseModel):
    document_id: uuid.UUID
    title: str
    heading: str | None
    text: str
    score: float


class SearchOut(BaseModel):
    query: str
    embedding_model: str
    stale_chunks: int
    results: list[PassageOut]


class ReindexOut(BaseModel):
    reindexed: int
    embedding_model: str


class ExamplesOut(BaseModel):
    added: int
    skipped: int


def document_out(row: DocumentRow) -> DocumentOut:
    d = row.document
    return DocumentOut(
        id=d.id,
        title=d.title,
        source=d.source,
        characters=len(d.content),
        chunks=row.chunks,
        stale_chunks=row.stale_chunks,
        created_at=d.created_at,
        updated_at=d.updated_at,
    )
