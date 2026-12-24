from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin
from sahayak.db.types import UTCDateTime, str_enum
from sahayak.models.actor import ActorType


class RefundStatus(enum.StrEnum):
    pending_approval = "pending_approval"  # above the auto-approve limit, waiting for a person
    approved = "approved"
    rejected = "rejected"
    processed = "processed"  # the money has gone back to the customer


class Refund(IdMixin, CreatedAtMixin, Base):
    """Money returned for one order line. A rejected refund does not count against the line."""

    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        # At most one refund that still counts per order line. It is what makes a repeated
        # request (a retry, a double click, two chats at once) safe: the second one cannot
        # create a second payout, whatever the code above it does.
        Index(
            "uq_refunds_one_active_per_item",
            "order_item_id",
            unique=True,
            sqlite_where=text("status != 'rejected'"),
            postgresql_where=text("status != 'rejected'"),
        ),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    order_item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("order_items.id", ondelete="CASCADE"), index=True
    )
    amount_minor: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(200))
    status: Mapped[RefundStatus] = mapped_column(
        str_enum(RefundStatus, name="refund_status"), default=RefundStatus.pending_approval
    )
    requested_by: Mapped[ActorType] = mapped_column(
        str_enum(ActorType, name="refund_requested_by", length=12), default=ActorType.agent
    )
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # The conversation the customer asked in, so the decision can be sent back to them there.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Who decided, as text, so it survives the person leaving. "Auto-approved" within the limit.
    decided_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
