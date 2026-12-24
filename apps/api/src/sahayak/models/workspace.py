from __future__ import annotations

from sqlalchemy import CheckConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin, UpdatedAtMixin


class Workspace(IdMixin, CreatedAtMixin, UpdatedAtMixin, Base):
    """One store. Everything else in the system belongs to exactly one workspace."""

    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint("auto_approve_limit_minor >= 0", name="auto_approve_limit_not_negative"),
        CheckConstraint("return_window_days BETWEEN 0 AND 90", name="return_window_days_range"),
    )

    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    # Money is stored in minor units (paise), so 200000 means 2,000 rupees. Refunds up to this
    # amount are approved by the agent. Anything above waits for a person.
    auto_approve_limit_minor: Mapped[int] = mapped_column(Integer, default=200_000)
    return_window_days: Mapped[int] = mapped_column(Integer, default=10)
