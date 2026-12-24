from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.agent.runtime import TurnResult, run_turn
from sahayak.agent.stream import CONSOLE_EVENTS, turn_events
from sahayak.api.deps import (
    AgentDep,
    EmbedderDep,
    LLMDep,
    NowDep,
    Principal,
    SessionDep,
    SettingsDep,
    ViewerDep,
)
from sahayak.models import Conversation, ConversationStatus
from sahayak.schemas.conversation import (
    ConversationCreate,
    ConversationDetail,
    ConversationOut,
    MessageOut,
    SendMessage,
    StateChange,
    TurnOut,
    conversation_out,
    message_out,
    row_out,
)
from sahayak.schemas.page import Page
from sahayak.services import audit
from sahayak.services import conversations as conversation_service
from sahayak.services import workspace as workspace_service

router = APIRouter(prefix="/conversations", tags=["conversations"])


def _turn_out(conversation: Conversation, result: TurnResult) -> TurnOut:
    return TurnOut(
        user_message=message_out(result.user_message),
        messages=[message_out(m) for m in result.messages],
        status=conversation.status,
    )


@router.post(
    "",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
    summary="Start a conversation (agent and up)",
)
async def create_conversation(
    body: ConversationCreate, principal: AgentDep, session: SessionDep
) -> ConversationOut:
    conversation = await conversation_service.create_conversation(
        session,
        principal.workspace_id,
        customer_id=body.customer_id,
        channel=body.channel,
        language=body.language,
    )
    customer = await conversation_service.get_customer_of(session, conversation)
    return conversation_out(conversation, customer.name if customer else None, 0)


@router.get(
    "",
    response_model=Page[ConversationOut],
    summary="Conversations, most recently active first",
)
async def list_conversations(
    principal: ViewerDep,
    session: SessionDep,
    status: ConversationStatus | None = None,
    customer_id: uuid.UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[ConversationOut]:
    rows, total = await conversation_service.list_conversations(
        session,
        principal.workspace_id,
        status=status,
        customer_id=customer_id,
        limit=limit,
        offset=offset,
    )
    return Page(items=[row_out(r) for r in rows], total=total, limit=limit, offset=offset)


async def _locked(
    session: AsyncSession, principal: Principal, conversation_id: uuid.UUID
) -> Conversation:
    return await conversation_service.get_conversation(
        session, principal.workspace_id, conversation_id, for_update=True
    )


@router.post(
    "/{conversation_id}/reply",
    response_model=MessageOut,
    status_code=status.HTTP_201_CREATED,
    summary="Answer the shopper as a person, which takes the conversation over (agent and up)",
)
async def reply_as_staff(
    conversation_id: uuid.UUID,
    body: SendMessage,
    principal: AgentDep,
    session: SessionDep,
    now: NowDep,
) -> MessageOut:
    conversation = await _locked(session, principal, conversation_id)
    author = principal.user.full_name
    message = await conversation_service.staff_reply(
        session, conversation, body.text, author=author, now=now
    )
    audit.record(
        session,
        principal.workspace_id,
        principal.actor,
        "conversation.staff_reply",
        f"{author} replied to a conversation",
        target_type="conversation",
        target_id=conversation.id,
    )
    await session.commit()
    return message_out(message)


@router.post(
    "/{conversation_id}/state",
    response_model=ConversationOut,
    summary="Take a conversation over, resolve it, or hand it back to Sahayak (agent and up)",
)
async def change_state(
    conversation_id: uuid.UUID,
    body: StateChange,
    principal: AgentDep,
    session: SessionDep,
    now: NowDep,
) -> ConversationOut:
    conversation = await _locked(session, principal, conversation_id)
    author = principal.user.full_name
    if body.action == "take_over":
        conversation_service.take_over(conversation, author)
        said, code = f"{author} took a conversation over", "conversation.taken_over"
    elif body.action == "resolve":
        conversation_service.resolve(conversation, now)
        said, code = f"{author} resolved a conversation", "conversation.resolved"
    else:
        conversation_service.hand_back(conversation)
        said, code = f"{author} handed a conversation back to Sahayak", "conversation.handed_back"
    audit.record(
        session,
        principal.workspace_id,
        principal.actor,
        code,
        said,
        target_type="conversation",
        target_id=conversation.id,
    )
    await session.commit()
    customer = await conversation_service.get_customer_of(session, conversation)
    count = len(await conversation_service.list_messages(session, conversation.id))
    return conversation_out(conversation, customer.name if customer else None, count)


@router.get(
    "/{conversation_id}",
    response_model=ConversationDetail,
    summary="One conversation with every message, tool call and tool result",
)
async def read_conversation(
    conversation_id: uuid.UUID, principal: ViewerDep, session: SessionDep
) -> ConversationDetail:
    conversation = await conversation_service.get_conversation(
        session, principal.workspace_id, conversation_id
    )
    customer = await conversation_service.get_customer_of(session, conversation)
    messages = await conversation_service.list_messages(session, conversation.id)
    base = conversation_out(conversation, customer.name if customer else None, len(messages))
    return ConversationDetail(**base.model_dump(), messages=[message_out(m) for m in messages])


@router.post(
    "/{conversation_id}/messages",
    response_model=TurnOut,
    summary="Say something and wait for the agent's whole answer (agent and up)",
)
async def send_message(
    conversation_id: uuid.UUID,
    body: SendMessage,
    principal: AgentDep,
    session: SessionDep,
    llm: LLMDep,
    embedder: EmbedderDep,
    settings: SettingsDep,
    now: NowDep,
) -> TurnOut:
    conversation = await conversation_service.get_conversation(
        session, principal.workspace_id, conversation_id, for_update=True
    )
    workspace = await workspace_service.get_workspace(session, principal.workspace_id)
    result = await run_turn(
        session=session,
        llm=llm,
        embedder=embedder,
        workspace=workspace,
        conversation=conversation,
        text=body.text,
        now=now,
        max_steps=settings.agent_max_steps,
    )
    return _turn_out(conversation, result)


@router.post(
    "/{conversation_id}/messages/stream",
    summary="Say something and watch the answer arrive (server-sent events, agent and up)",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Events: user_message, token, reset, tool_call, tool_result, then "
            "done (the whole turn) or error.",
            "content": {"text/event-stream": {}},
        }
    },
)
async def stream_message(
    conversation_id: uuid.UUID,
    body: SendMessage,
    request: Request,
    principal: AgentDep,
    session: SessionDep,
    llm: LLMDep,
    embedder: EmbedderDep,
    settings: SettingsDep,
    now: NowDep,
) -> StreamingResponse:
    # A missing conversation is a plain 404, not an error event inside a stream.
    await conversation_service.get_conversation(session, principal.workspace_id, conversation_id)
    events = turn_events(
        sessionmaker=request.app.state.sessionmaker,
        workspace_id=principal.workspace_id,
        conversation_id=conversation_id,
        text=body.text,
        llm=llm,
        embedder=embedder,
        max_steps=settings.agent_max_steps,
        now=now,
        forward=CONSOLE_EVENTS,
        finish=lambda conversation, result: _turn_out(conversation, result).model_dump(mode="json"),
    )
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
