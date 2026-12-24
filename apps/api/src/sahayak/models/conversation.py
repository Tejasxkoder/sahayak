from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.core.clock import utcnow
from sahayak.db.base import Base, CreatedAtMixin, IdMixin
from sahayak.db.types import UTCDateTime, str_enum
from sahayak.models.customer import Language


class Channel(enum.StrEnum):
    chat = "chat"
    voice = "voice"


class ConversationStatus(enum.StrEnum):
    open = "open"
    needs_human = "needs_human"  # the agent handed it over and a person should reply


class Conversation(IdMixin, CreatedAtMixin, Base):
    """One support conversation between a shopper and the agent."""

    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_workspace_last_message", "workspace_id", "last_message_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    # Set when the store knows who is chatting. The agent may then look at this customer's
    # orders without asking for proof. Left empty, it has to be given an order's email or phone.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    channel: Mapped[Channel] = mapped_column(
        str_enum(Channel, name="conversation_channel", length=12), default=Channel.chat
    )
    status: Mapped[ConversationStatus] = mapped_column(
        str_enum(ConversationStatus, name="conversation_status", length=16),
        default=ConversationStatus.open,
    )
    language: Mapped[Language | None] = mapped_column(
        str_enum(Language, name="conversation_language", length=12), nullable=True
    )
    title: Mapped[str | None] = mapped_column(String(120), nullable=True)
    handoff_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Order lookups that did not match the email or phone given. At the limit the agent stops
    # trying and hands over, so a stranger cannot guess their way into someone's orders.
    failed_lookups: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # A teammate who took the conversation over. While it is set the agent stays quiet: the
    # shopper's messages are saved and the teammate answers them.
    handled_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_message_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
