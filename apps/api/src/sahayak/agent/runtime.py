"""One turn of a conversation: the customer says something, the agent answers.

Everything a turn writes (the customer's message, each model answer, each tool call and its
result, a handoff, the audit record) is saved in a single transaction at the end. A turn that
fails halfway leaves nothing behind, so the customer can simply send the message again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.agent.graph import AGENT_GRAPH, AgentDeps, Emit
from sahayak.agent.prompts import build_system_prompt
from sahayak.agent.tools import ToolContext
from sahayak.knowledge import Embedder
from sahayak.llm import ChatMessage, LLMProvider, ToolCall
from sahayak.models import Conversation, Message, MessageRole, Workspace
from sahayak.services import conversations as conversation_service

HISTORY_LIMIT = 40  # messages the model gets to see, newest last


@dataclass(frozen=True, slots=True)
class TurnResult:
    user_message: Message
    messages: list[Message]  # everything the agent produced, in order


def to_chat_message(row: Message) -> ChatMessage:
    return ChatMessage(
        role=row.role.value,  # type: ignore[arg-type]
        content=row.content,
        tool_calls=tuple(
            ToolCall(
                id=c["id"],
                name=c["name"],
                arguments=c.get("arguments") or {},
                extra=c.get("extra"),
                invalid=c.get("invalid"),
            )
            for c in row.tool_calls or []
        ),
        tool_call_id=row.tool_call_id,
        name=row.tool_name,
        provider=row.provider,
        model=row.model,
    )


def recent_history(rows: list[Message]) -> list[Message]:
    """The last HISTORY_LIMIT messages, starting at a customer message so that a tool result is
    never separated from the tool call it answers."""
    if len(rows) <= HISTORY_LIMIT:
        return rows
    tail = rows[-HISTORY_LIMIT:]
    for start, row in enumerate(tail):
        if row.role is MessageRole.user:
            return tail[start:]
    return []


def _to_row(conversation_id: uuid.UUID, position: int, message: ChatMessage) -> Message:
    return Message(
        conversation_id=conversation_id,
        position=position,
        role=MessageRole(message.role),
        content=message.content,
        tool_calls=[
            {
                "id": c.id,
                "name": c.name,
                "arguments": c.arguments,
                "extra": c.extra,
                "invalid": c.invalid,
            }
            for c in message.tool_calls
        ],
        tool_call_id=message.tool_call_id,
        # Clamped to the column sizes. A model that invents a very long name must not be able to
        # fail the save, which Postgres (unlike SQLite) would do.
        tool_name=message.name[:64] if message.name else None,
        provider=message.provider[:24] if message.provider else None,
        model=message.model[:120] if message.model else None,
        prompt_tokens=message.prompt_tokens,
        completion_tokens=message.completion_tokens,
        latency_ms=message.latency_ms,
    )


async def _no_events(_: str, __: dict[str, Any]) -> None:
    return None


async def run_turn(
    *,
    session: AsyncSession,
    llm: LLMProvider,
    workspace: Workspace,
    conversation: Conversation,
    text: str,
    now: datetime,
    max_steps: int,
    emit: Emit = _no_events,
    embedder: Embedder | None = None,
) -> TurnResult:
    existing = await conversation_service.list_messages(session, conversation.id)
    history = [to_chat_message(row) for row in recent_history(existing)]
    position = await session.scalar(
        select(func.max(Message.position)).where(Message.conversation_id == conversation.id)
    )
    next_position = 0 if position is None else position + 1

    user_row = _to_row(conversation.id, next_position, ChatMessage("user", text))
    session.add(user_row)
    await session.flush()
    await emit("user_message", {"id": str(user_row.id), "position": next_position})

    if conversation.handled_by:
        # A teammate has this conversation. Keep what the shopper said and let the teammate answer.
        conversation.title = conversation.title or " ".join(text.split())[:80]
        conversation.last_message_at = now
        conversation.resolved_at = None
        await session.commit()
        return TurnResult(user_message=user_row, messages=[])

    customer = await conversation_service.get_customer_of(session, conversation)
    ctx = ToolContext(session, workspace, conversation, customer, now, embedder)
    deps = AgentDeps(
        llm=llm,
        ctx=ctx,
        system_prompt=build_system_prompt(workspace, customer, now, conversation.channel),
        emit=emit,
    )
    state = await AGENT_GRAPH.ainvoke(
        {
            "messages": [*history, ChatMessage("user", text)],
            "steps": 0,
            "max_steps": max_steps,
        },
        context=deps,
    )

    produced = state["messages"][len(history) + 1 :]
    rows = [_to_row(conversation.id, next_position + 1 + n, m) for n, m in enumerate(produced)]
    session.add_all(rows)

    if conversation.title is None:
        conversation.title = " ".join(text.split())[:80]
    conversation.last_message_at = now
    conversation.resolved_at = None  # a shopper who writes again reopens a resolved conversation
    await session.commit()
    return TurnResult(user_message=user_row, messages=rows)
