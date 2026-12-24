from __future__ import annotations

import enum
import uuid

from sqlalchemy import ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin
from sahayak.db.types import str_enum


class Language(enum.StrEnum):
    en = "en"
    hi = "hi"
    hinglish = "hinglish"  # Hindi written in the Roman script, mixed with English


class Customer(IdMixin, CreatedAtMixin, Base):
    """A shopper of one store. Not a console user: customers never sign in to Sahayak."""

    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "email", name="uq_customers_workspace_email"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # Both are optional: a customer who only ever phoned in has no email.
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(24), nullable=True)
    language: Mapped[Language] = mapped_column(
        str_enum(Language, name="customer_language", length=12), default=Language.en
    )
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
