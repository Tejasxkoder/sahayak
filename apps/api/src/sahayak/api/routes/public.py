from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, status
from fastapi.responses import StreamingResponse

from sahayak.agent.runtime import run_turn
from sahayak.agent.stream import PUBLIC_EVENTS, turn_events
from sahayak.api.deps import (
    ClientAddressDep,
    EmbedderDep,
    LimiterDep,
    LLMDep,
    NowDep,
    SessionDep,
    SettingsDep,
)
from sahayak.api.public_access import PublicAccess, PublicDep
from sahayak.core.clock import utcnow
from sahayak.core.errors import Forbidden, NotFound
from sahayak.models import Channel, KeyKind
from sahayak.schemas.conversation import SendMessage
from sahayak.schemas.public import (
    PublicConversation,
    PublicConversationCreate,
    PublicConversationOut,
    PublicTurn,
    public_messages,
)
from sahayak.services import chat_token
from sahayak.services import conversations as conversation_service
from sahayak.services import customers as customer_service
from sahayak.services import workspace as workspace_service

router = APIRouter(prefix="/public", tags=["public"])


@router.post(
    "/conversations",
    response_model=PublicConversationOut,
    status_code=status.HTTP_201_CREATED,
    summary="Start a chat. Send the API key, get back a token for this chat only",
)
async def start_conversation(
    body: PublicConversationCreate,
    access: PublicDep,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    address: ClientAddressDep,
) -> PublicConversationOut:
    if access.conversation_id is not None:
        raise Forbidden("Start a chat with the API key, not a chat token", code="key_required")
    is_secret = access.key.kind is KeyKind.secret
    if not is_secret:
        limiter.enforce(
            f"public:new:{address}",
            limit=settings.public_conversations_per_ip_hour,
            window=3600,
            what="new chats",
        )
    customer_id = body.customer_id
    if body.customer_id or body.customer_email:
        if not is_secret:
            raise Forbidden("Only a secret key may say who is chatting", code="secret_key_required")
        if body.customer_email and not customer_id:
            customer = await customer_service.find_by_email(
                session, access.workspace_id, body.customer_email
            )
            if customer is None:
                raise NotFound("Customer not found", code="customer_not_found")
            customer_id = customer.id
    conversation = await conversation_service.create_conversation(
        session,
        access.workspace_id,
        customer_id=customer_id,
        channel=Channel.chat,
        language=body.language,
    )
    token = chat_token.create_chat_token(
        settings,
        key_id=access.key.id,
        workspace_id=access.workspace_id,
        conversation_id=conversation.id,
        now=utcnow(),  # the token is checked against the real clock when it comes back
    )
    return PublicConversationOut(
        conversation_id=conversation.id,
        token=token,
        expires_in_seconds=chat_token.lifetime_seconds(settings),
        status=conversation.status,
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=PublicConversation,
    summary="What has been said so far",
)
async def read_conversation(
    conversation_id: uuid.UUID, access: PublicDep, session: SessionDep
) -> PublicConversation:
    access.check_conversation(conversation_id)
    conversation = await conversation_service.get_conversation(
        session, access.workspace_id, conversation_id
    )
    messages = await conversation_service.list_messages(session, conversation.id)
    return PublicConversation(
        conversation_id=conversation.id,
        status=conversation.status,
        messages=public_messages(messages),
    )


def _within_message_limit(
    access: PublicAccess,
    limiter: LimiterDep,
    settings: SettingsDep,
    conversation_id: uuid.UUID,
) -> None:
    access.check_conversation(conversation_id)
    limiter.enforce(
        f"public:msg:{conversation_id}",
        limit=settings.public_messages_per_conversation_minute,
        window=60,
        what="messages",
    )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=PublicTurn,
    summary="Say something and wait for the agent's whole answer",
)
async def send_message(
    conversation_id: uuid.UUID,
    body: SendMessage,
    access: PublicDep,
    session: SessionDep,
    llm: LLMDep,
    embedder: EmbedderDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    now: NowDep,
) -> PublicTurn:
    _within_message_limit(access, limiter, settings, conversation_id)
    conversation = await conversation_service.get_conversation(
        session, access.workspace_id, conversation_id, for_update=True
    )
    workspace = await workspace_service.get_workspace(session, access.workspace_id)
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
    return PublicTurn(messages=public_messages(result.messages), status=conversation.status)


@router.post(
    "/conversations/{conversation_id}/messages/stream",
    summary="Say something and watch the answer arrive (server-sent events)",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Events: token (a piece of the reply), reset (throw away what was "
            "shown for this reply, the agent is going to look something up first), then done "
            "(the finished replies) or error.",
            "content": {"text/event-stream": {}},
        }
    },
)
async def stream_message(
    conversation_id: uuid.UUID,
    body: SendMessage,
    request: Request,
    access: PublicDep,
    session: SessionDep,
    llm: LLMDep,
    embedder: EmbedderDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    now: NowDep,
) -> StreamingResponse:
    _within_message_limit(access, limiter, settings, conversation_id)
    # A missing conversation is a plain 404, not an error event inside a stream.
    await conversation_service.get_conversation(session, access.workspace_id, conversation_id)
    events = turn_events(
        sessionmaker=request.app.state.sessionmaker,
        workspace_id=access.workspace_id,
        conversation_id=conversation_id,
        text=body.text,
        llm=llm,
        embedder=embedder,
        max_steps=settings.agent_max_steps,
        now=now,
        forward=PUBLIC_EVENTS,
        finish=lambda conversation, result: PublicTurn(
            messages=public_messages(result.messages), status=conversation.status
        ).model_dump(mode="json"),
    )
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
