"""What the public API says. Unlike the console's, it never shows tool calls or tool results:
those hold other customers' data and the agent's own workings, and are not the shopper's to see."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from sahayak.models import ConversationStatus, Language, Message, MessageRole
from sahayak.schemas.common import Email

KNOWLEDGE_TOOL = "search_knowledge_base"


class PublicConversationCreate(BaseModel):
    language: Language | None = None
    # Who is chatting, when your own server knows. Only a secret key may say so. With either of
    # these the agent shows that customer's orders without asking for proof, so a publishable
    # key, which sits in a web page, may not send them.
    customer_id: uuid.UUID | None = None
    customer_email: Email | None = None


class PublicConversationOut(BaseModel):
    conversation_id: uuid.UUID
    token: str = Field(description="Send as 'Authorization: Bearer <token>' for this chat only")
    expires_in_seconds: int
    status: ConversationStatus


class PublicSource(BaseModel):
    n: int = Field(description="The number the reply cites, as [n]")
    title: str
    section: str | None


class PublicMessage(BaseModel):
    id: uuid.UUID
    role: Literal["customer", "assistant"]
    text: str
    sources: list[PublicSource] = Field(default_factory=list)
    created_at: datetime


class PublicConversation(BaseModel):
    conversation_id: uuid.UUID
    status: ConversationStatus
    messages: list[PublicMessage]


class PublicTurn(BaseModel):
    messages: list[PublicMessage] = Field(description="The replies this message got")
    status: ConversationStatus


def _sources(tool_content: str | None) -> list[PublicSource]:
    try:
        passages = json.loads(tool_content or "{}").get("passages") or []
        return [
            PublicSource(n=int(p["n"]), title=str(p["source"]), section=p.get("section"))
            for p in passages
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def public_messages(messages: Iterable[Message]) -> list[PublicMessage]:
    """The shopper's side of a conversation: what they typed and what the agent said to them.

    An assistant message that only asks for tools, and every tool result, is left out. Each
    reply carries the help articles that its [1], [2] markers point to.
    """
    out: list[PublicMessage] = []
    sources: list[PublicSource] = []
    for message in messages:
        if message.role is MessageRole.user:
            sources = []
            out.append(
                PublicMessage(
                    id=message.id,
                    role="customer",
                    text=message.content or "",
                    created_at=message.created_at,
                )
            )
        elif message.role is MessageRole.tool:
            if message.tool_name == KNOWLEDGE_TOOL:
                sources = _sources(message.content) or sources
        elif message.content and not message.tool_calls:
            out.append(
                PublicMessage(
                    id=message.id,
                    role="assistant",
                    text=message.content,
                    sources=sources,
                    created_at=message.created_at,
                )
            )
    return out
