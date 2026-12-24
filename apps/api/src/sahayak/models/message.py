from __future__ import annotations

import enum
import uuid
from typing import Any

from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin
from sahayak.db.types import str_enum


class MessageRole(enum.StrEnum):
    user = "user"  # what the shopper typed
    assistant = "assistant"  # what the agent said, or the tools it asked for
    tool = "tool"  # what a tool answered to the agent, never shown to the shopper


class Message(IdMixin, CreatedAtMixin, Base):
    """One turn of a conversation, kept exactly as the agent saw it so a turn can be replayed.

    ``position`` counts from 0 inside the conversation. It orders the messages (several are
    written in the same instant) and stops two overlapping turns from both claiming a slot.
    """

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position", name="uq_messages_conversation_position"),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    role: Mapped[MessageRole] = mapped_column(str_enum(MessageRole, name="message_role", length=12))
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # On an assistant message: [{"id", "name", "arguments", "extra"}] for each tool it called.
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list
    )
    tool_call_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Which model wrote an assistant message, and what it cost.
    provider: Mapped[str | None] = mapped_column(String(24), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
