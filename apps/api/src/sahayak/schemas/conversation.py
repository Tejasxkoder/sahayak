"""What the API says about conversations and their messages."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from sahayak.models import Channel, Conversation, ConversationStatus, Language, Message, MessageRole
from sahayak.schemas.store import CustomerRef
from sahayak.services.conversations import ConversationRow


class ConversationCreate(BaseModel):
    # Who is chatting, when the store knows. Without it the agent asks for proof before it
    # shows an order.
    customer_id: uuid.UUID | None = None
    channel: Channel = Channel.chat
    language: Language | None = None


class ConversationOut(BaseModel):
    id: uuid.UUID
    channel: Channel
    status: ConversationStatus
    language: Language | None
    title: str | None
    handoff_reason: str | None
    handled_by: str | None = Field(description="The teammate who took it over, if one did")
    resolved_at: datetime | None
    customer: CustomerRef | None
    message_count: int
    last_message_at: datetime
    created_at: datetime


class ToolCallOut(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class MessageOut(BaseModel):
    id: uuid.UUID
    position: int
    role: MessageRole
    content: str | None
    tool_calls: list[ToolCallOut]
    tool_call_id: str | None
    tool_name: str | None
    # Which AI model wrote it and what it cost. Empty on the customer's own messages.
    provider: str | None
    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int | None
    created_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class SendMessage(BaseModel):
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("the message is empty")
        return value


class StateChange(BaseModel):
    action: Literal["take_over", "resolve", "hand_back"]


class TurnOut(BaseModel):
    user_message: MessageOut
    messages: list[MessageOut]  # what the agent produced: tool calls, tool results, the reply
    status: ConversationStatus


class ProviderStatusOut(BaseModel):
    name: str
    model: str | None
    state: str
    cooling_seconds: int
    last_error: str | None


class ProviderCheckOut(BaseModel):
    name: str
    model: str | None
    ok: bool
    latency_ms: int | None
    error: str | None
    detail: str | None


def message_out(message: Message) -> MessageOut:
    return MessageOut(
        id=message.id,
        position=message.position,
        role=message.role,
        content=message.content,
        # The provider's private extras (like Gemini's thought signature) stay in the database.
        tool_calls=[
            ToolCallOut(id=c["id"], name=c["name"], arguments=c.get("arguments") or {})
            for c in message.tool_calls or []
        ],
        tool_call_id=message.tool_call_id,
        tool_name=message.tool_name,
        provider=message.provider,
        model=message.model,
        prompt_tokens=message.prompt_tokens,
        completion_tokens=message.completion_tokens,
        latency_ms=message.latency_ms,
        created_at=message.created_at,
    )


def conversation_out(
    conversation: Conversation, customer_name: str | None, message_count: int
) -> ConversationOut:
    return ConversationOut(
        id=conversation.id,
        channel=conversation.channel,
        status=conversation.status,
        language=conversation.language,
        title=conversation.title,
        handoff_reason=conversation.handoff_reason,
        handled_by=conversation.handled_by,
        resolved_at=conversation.resolved_at,
        customer=(
            CustomerRef(id=conversation.customer_id, name=customer_name)
            if conversation.customer_id and customer_name
            else None
        ),
        message_count=message_count,
        last_message_at=conversation.last_message_at,
        created_at=conversation.created_at,
    )


def row_out(row: ConversationRow) -> ConversationOut:
    name = row.customer.name if row.customer else None
    return conversation_out(row.conversation, name, row.message_count)
