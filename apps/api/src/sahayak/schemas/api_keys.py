from __future__ import annotations

import uuid
from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

from sahayak.models import ApiKey, KeyKind


def normalize_origin(value: str) -> str:
    """``https://Shop.example.com/`` becomes ``https://shop.example.com``. Anything with a path,
    a query, a login or no host is refused: an origin names a site, not a page."""
    parts = urlsplit(value.strip())
    ok = (
        parts.scheme in ("http", "https")
        and parts.hostname
        and not parts.username
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    )
    if not ok:
        raise ValueError(f"{value!r} is not an origin like https://shop.example.com")
    return f"{parts.scheme}://{parts.netloc.lower()}"


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: KeyKind
    allowed_origins: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("name")
    @classmethod
    def _trim(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("the name is empty")
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _origins(cls, value: list[str]) -> list[str]:
        return sorted({normalize_origin(origin) for origin in value})

    @model_validator(mode="after")
    def _publishable_needs_pages(self) -> ApiKeyCreate:
        if self.kind is KeyKind.publishable and not self.allowed_origins:
            raise ValueError("a publishable key needs the pages it may be used from")
        if self.kind is KeyKind.secret and self.allowed_origins:
            raise ValueError("a secret key is not tied to pages, leave allowed_origins out")
        return self


class ApiKeyOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: KeyKind
    prefix: str
    allowed_origins: list[str]
    created_by: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None

    @classmethod
    def of(cls, key: ApiKey) -> ApiKeyOut:
        return cls(
            id=key.id,
            name=key.name,
            kind=key.kind,
            prefix=key.prefix,
            allowed_origins=list(key.allowed_origins or []),
            created_by=key.created_by,
            created_at=key.created_at,
            last_used_at=key.last_used_at,
            revoked_at=key.revoked_at,
        )


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="The key. It is shown this once and cannot be read again.")
