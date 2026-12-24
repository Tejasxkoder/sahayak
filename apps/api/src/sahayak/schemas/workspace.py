from __future__ import annotations

import uuid
from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from sahayak.schemas.common import Name


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    currency: str
    timezone: str
    # Minor units: 200000 is 2,000 rupees. Refunds up to this amount need no human approval.
    auto_approve_limit_minor: int
    return_window_days: int
    created_at: datetime


class WorkspaceUpdate(BaseModel):
    """Only the fields that are sent change. Sending null for one is an error, not a reset."""

    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    auto_approve_limit_minor: int | None = Field(default=None, ge=0, le=100_000_000)
    return_window_days: int | None = Field(default=None, ge=0, le=90)

    @model_validator(mode="after")
    def _no_nulls(self) -> Self:
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self
