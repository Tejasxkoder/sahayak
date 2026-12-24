from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin
from sahayak.db.types import UTCDateTime, str_enum


class KeyKind(enum.StrEnum):
    publishable = "publishable"  # goes into a web page, so it can only start and continue chats
    secret = "secret"  # stays on the store's server


class ApiKey(IdMixin, CreatedAtMixin, Base):
    """A key the store's website or server uses to reach the public API.

    Only a hash of the key is kept. The key itself is shown once, when it is made.
    """

    __tablename__ = "api_keys"
    __table_args__ = (UniqueConstraint("prefix", name="uq_api_keys_prefix"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[KeyKind] = mapped_column(str_enum(KeyKind, name="api_key_kind", length=12))
    # The first characters of the key, so a person can tell keys apart and the server can find
    # the row without scanning. Not secret.
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64))
    # Pages allowed to use a publishable key, as scheme://host[:port]. Empty for secret keys.
    allowed_origins: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list
    )
    created_by: Mapped[str] = mapped_column(String(160))
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
