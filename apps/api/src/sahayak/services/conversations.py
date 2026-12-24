from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import NotFound
from sahayak.models import (
    Channel,
    Conversation,
    ConversationStatus,
    Customer,
    Language,
    Message,
    MessageRole,
)


@dataclass(frozen=True, slots=True)
class ConversationRow:
    conversation: Conversation
    customer: Customer | None
    message_count: int


async def create_conversation(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    customer_id: uuid.UUID | None,
    channel: Channel,
    language: Language | None,
) -> Conversation:
    if customer_id is not None:
        found = await session.scalar(
            select(Customer.id).where(
                Customer.workspace_id == workspace_id, Customer.id == customer_id
            )
        )
        if found is None:
            raise NotFound("Customer not found", code="customer_not_found")
    conversation = Conversation(
        workspace_id=workspace_id, customer_id=customer_id, channel=channel, language=language
    )
    session.add(conversation)
    await session.commit()
    return conversation


async def get_conversation(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Conversation:
    """A conversation of this workspace. ``for_update`` makes a second turn on the same
    conversation wait for the first (on Postgres), so replies cannot interleave."""
    query = select(Conversation).where(
        Conversation.workspace_id == workspace_id, Conversation.id == conversation_id
    )
    if for_update:
        query = query.with_for_update()
    conversation = await session.scalar(query)
    if conversation is None:
        raise NotFound("Conversation not found", code="conversation_not_found")
    return conversation


async def get_customer_of(session: AsyncSession, conversation: Conversation) -> Customer | None:
    if conversation.customer_id is None:
        return None
    return await session.scalar(
        select(Customer).where(
            Customer.workspace_id == conversation.workspace_id,
            Customer.id == conversation.customer_id,
        )
    )


async def list_conversations(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    status: ConversationStatus | None,
    customer_id: uuid.UUID | None,
    limit: int,
    offset: int,
) -> tuple[list[ConversationRow], int]:
    filters = [Conversation.workspace_id == workspace_id]
    if status:
        filters.append(Conversation.status == status)
    if customer_id:
        filters.append(Conversation.customer_id == customer_id)

    total = await session.scalar(select(func.count()).select_from(Conversation).where(*filters))
    rows = await session.execute(
        select(Conversation, Customer, func.count(Message.id))
        .outerjoin(Customer, Customer.id == Conversation.customer_id)
        .outerjoin(Message, Message.conversation_id == Conversation.id)
        .where(*filters)
        .group_by(Conversation.id, Customer.id)
        .order_by(Conversation.last_message_at.desc(), Conversation.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [ConversationRow(c, cust, count) for c, cust, count in rows], total or 0


async def list_messages(session: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
    rows = await session.scalars(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.position)
    )
    return list(rows)


NOTICE_PROVIDER = "Sahayak agent"


async def append_notice(
    session: AsyncSession, conversation: Conversation, text: str, *, now: datetime
) -> Message:
    """Add a message from the assistant that code wrote, such as a refund decision. The caller
    holds the conversation's row lock, so the position cannot clash with a turn in progress."""
    last = await session.scalar(
        select(func.max(Message.position)).where(Message.conversation_id == conversation.id)
    )
    message = Message(
        conversation_id=conversation.id,
        position=0 if last is None else last + 1,
        role=MessageRole.assistant,
        content=text,
        tool_calls=[],
        provider=NOTICE_PROVIDER,
    )
    session.add(message)
    conversation.last_message_at = now
    await session.flush()
    return message


STAFF_PROVIDER = "staff"


async def _next_position(session: AsyncSession, conversation_id: uuid.UUID) -> int:
    last = await session.scalar(
        select(func.max(Message.position)).where(Message.conversation_id == conversation_id)
    )
    return 0 if last is None else last + 1


async def staff_reply(
    session: AsyncSession,
    conversation: Conversation,
    text: str,
    *,
    author: str,
    now: datetime,
) -> Message:
    """A teammate's answer to the shopper. It is kept as an assistant message so the agent, the
    widget and the history all read it like any other reply; ``provider`` and ``model`` say who
    wrote it. Writing one takes the conversation over, so the agent does not talk over it."""
    message = Message(
        conversation_id=conversation.id,
        position=await _next_position(session, conversation.id),
        role=MessageRole.assistant,
        content=text,
        tool_calls=[],
        provider=STAFF_PROVIDER,
        model=author[:120],
    )
    session.add(message)
    take_over(conversation, author)
    conversation.last_message_at = now
    await session.flush()
    return message


def take_over(conversation: Conversation, author: str) -> None:
    conversation.status = ConversationStatus.needs_human
    conversation.handled_by = author[:120]
    conversation.resolved_at = None
    if not conversation.handoff_reason:
        conversation.handoff_reason = f"Taken over by {author}"[:300]


def resolve(conversation: Conversation, now: datetime) -> None:
    conversation.resolved_at = now


def hand_back(conversation: Conversation) -> None:
    """Sahayak answers again, and the conversation is open for anyone to see as such."""
    conversation.status = ConversationStatus.open
    conversation.handled_by = None
    conversation.handoff_reason = None
    conversation.resolved_at = None
