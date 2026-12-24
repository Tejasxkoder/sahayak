from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from sahayak.agent.runtime import run_turn
from sahayak.api.deps import (
    AgentDep,
    LimiterDep,
    NowDep,
    SessionDep,
    SettingsDep,
    ViewerDep,
    VoiceDep,
)
from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.ratelimit import RateLimiter, client_address
from sahayak.core.security import TokenError
from sahayak.models import Channel
from sahayak.schemas.voice import (
    AudioFormat,
    VoiceSessionIn,
    VoiceSessionOut,
    VoiceStatusOut,
)
from sahayak.services import conversations as conversation_service
from sahayak.services import voice as voice_service
from sahayak.services import workspace as workspace_service
from sahayak.voice import Voice, VoiceUnavailable
from sahayak.voice.deepgram import TTS_SAMPLE_RATE
from sahayak.voice.session import INPUT_RATE, AgentRunner, ResetSink, TokenSink, VoiceSession
from sahayak.voice.ticket import TICKET_SECONDS, Ticket, create_ticket, read_ticket

log = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"])

WS_PATH = "/api/v1/voice/ws"
# WebSocket close codes in the private range: the browser sees why it was turned away.
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN_ORIGIN = 4403
CLOSE_NOT_CONFIGURED = 4503
CLOSE_LIMIT = 4429


def _provider(voice: Voice) -> str | None:
    return voice.stt.name if voice.configured and voice.stt else None


@router.get("/status", response_model=VoiceStatusOut, summary="Voice setup and today's use")
async def voice_status(
    principal: ViewerDep,
    session: SessionDep,
    settings: SettingsDep,
    voice: VoiceDep,
    now: NowDep,
) -> VoiceStatusOut:
    workspace = await workspace_service.get_workspace(session, principal.workspace_id)
    budget = await voice_service.budget_today(session, workspace, settings, now)
    return VoiceStatusOut(
        configured=voice.configured,
        provider=_provider(voice),
        stt_model=settings.deepgram_stt_model if voice.configured else None,
        stt_language=settings.deepgram_stt_language,
        tts_model=settings.deepgram_tts_model if voice.configured else None,
        day=budget.day,
        stt_seconds_used=round(budget.stt_seconds_used, 1),
        stt_seconds_limit=budget.stt_seconds_limit,
        tts_characters_used=budget.tts_characters_used,
        tts_characters_limit=budget.tts_characters_limit,
        sessions=budget.sessions,
        exhausted=budget.exhausted,
    )


@router.post(
    "/sessions",
    response_model=VoiceSessionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Start talking: a ticket for the voice socket, or a pointer to browser speech",
)
async def start_voice_session(
    body: VoiceSessionIn,
    principal: AgentDep,
    session: SessionDep,
    settings: SettingsDep,
    voice: VoiceDep,
    now: NowDep,
    limiter: LimiterDep,
) -> VoiceSessionOut:
    """Never fails because speech is unavailable. When there is no key, or the workspace used up
    today's budget, it says ``mode: browser`` and the console speaks and listens with the
    browser instead."""
    limiter.enforce(
        f"voice:user:{principal.user.id}",
        limit=settings.voice_starts_per_minute,
        window=60,
        what="voice calls",
    )
    workspace = await workspace_service.get_workspace(session, principal.workspace_id)
    if body.conversation_id:
        conversation = await conversation_service.get_conversation(
            session, principal.workspace_id, body.conversation_id
        )
    else:
        conversation = await conversation_service.create_conversation(
            session,
            principal.workspace_id,
            customer_id=body.customer_id,
            channel=Channel.voice,
            language=None,
        )
    language = body.language or settings.deepgram_stt_language
    common = {
        "conversation_id": conversation.id,
        "language": language,
        "max_session_seconds": settings.voice_session_max_seconds,
    }
    if not voice.configured:
        return VoiceSessionOut(mode="browser", reason="not_configured", **common)
    if (await voice_service.budget_today(session, workspace, settings, now)).exhausted:
        return VoiceSessionOut(mode="browser", reason="daily_limit", **common)

    # The ticket is checked against the real clock when the socket opens, so it is made with it.
    ticket = create_ticket(
        settings,
        user_id=principal.user.id,
        workspace_id=principal.workspace_id,
        conversation_id=conversation.id,
        language=language,
        now=utcnow(),
    )
    return VoiceSessionOut(
        mode="deepgram",
        reason="ready",
        ticket=ticket,
        ws_path=WS_PATH,
        expires_in_seconds=TICKET_SECONDS,
        input=AudioFormat(encoding="linear16", sample_rate=INPUT_RATE),
        output=AudioFormat(encoding="linear16", sample_rate=TTS_SAMPLE_RATE),
        **common,
    )


# ---- the socket -----------------------------------------------------------------------------


def _agent_runner(websocket: WebSocket, ticket: Ticket) -> AgentRunner:
    """One agent turn for the ticket's conversation, using the same code as the chat endpoints."""
    app = websocket.app
    settings: Settings = app.state.settings

    async def run(text: str, on_token: TokenSink, on_reset: ResetSink) -> str:
        async def emit(event: str, data: dict[str, Any]) -> None:
            if event == "token":
                await on_token(data["text"])
            elif event == "reset":
                await on_reset()

        async with app.state.sessionmaker() as session:
            conversation = await conversation_service.get_conversation(
                session, ticket.workspace_id, ticket.conversation_id, for_update=True
            )
            workspace = await workspace_service.get_workspace(session, ticket.workspace_id)
            await run_turn(
                session=session,
                llm=app.state.llm,
                embedder=app.state.embedder,
                workspace=workspace,
                conversation=conversation,
                text=text,
                now=utcnow(),
                max_steps=settings.agent_max_steps,
                emit=emit,
            )
            return conversation.status.value

    return run


async def _incoming(websocket: WebSocket) -> AsyncIterator[bytes | dict[str, Any]]:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        if message.get("bytes") is not None:
            yield message["bytes"]
        elif message.get("text") is not None:
            try:
                data = json.loads(message["text"])
            except ValueError:
                continue
            if isinstance(data, dict):
                yield data


def _origin_allowed(websocket: WebSocket, settings: Settings) -> bool:
    """Browsers do not apply CORS to WebSockets, so the page that opens one is checked here."""
    origin = websocket.headers.get("origin")
    return origin is None or "*" in settings.cors_origins or origin in settings.cors_origins


@router.websocket("/ws")
async def voice_socket(websocket: WebSocket, ticket: str = Query(max_length=2048)) -> None:
    """The live call. See ``sahayak.voice.session`` for what is sent each way."""
    app = websocket.app
    settings: Settings = app.state.settings
    voice: Voice = app.state.voice
    if not _origin_allowed(websocket, settings):
        await websocket.close(code=CLOSE_FORBIDDEN_ORIGIN)
        return
    limiter: RateLimiter = app.state.limiter
    address = client_address(websocket, settings)
    allowance = limiter.hit(
        f"voice:socket:{address}", limit=settings.voice_starts_per_minute, window=60
    )
    if not allowance.allowed:
        await websocket.close(code=CLOSE_LIMIT)
        return
    try:
        claims = read_ticket(settings, ticket)
    except TokenError:
        await websocket.close(code=CLOSE_UNAUTHORIZED)
        return
    if voice.stt is None or voice.tts is None:
        await websocket.close(code=CLOSE_NOT_CONFIGURED)
        return

    sessionmaker = app.state.sessionmaker
    async with sessionmaker() as db:
        workspace = await workspace_service.get_workspace(db, claims.workspace_id)
    day = voice_service.workspace_day(workspace, utcnow())

    async def charge(stt_seconds: float, tts_characters: int) -> bool:
        budget = await voice_service.charge(
            sessionmaker,
            settings,
            claims.workspace_id,
            day,
            stt_seconds=stt_seconds,
            tts_characters=tts_characters,
        )
        return not budget.exhausted

    await websocket.accept()
    opened = await voice_service.charge(
        sessionmaker, settings, claims.workspace_id, day, sessions=1
    )
    if opened.exhausted:
        await websocket.send_json({"type": "limit", "reason": "daily_limit"})
        await websocket.close(code=CLOSE_LIMIT)
        return

    call = VoiceSession(
        stt=voice.stt,
        tts=voice.tts,
        language=claims.language,
        run_agent=_agent_runner(websocket, claims),
        send_json=websocket.send_json,
        send_audio=websocket.send_bytes,
        charge=charge,
        max_seconds=settings.voice_session_max_seconds,
    )
    code = 1000
    try:
        await call.run(_incoming(websocket))
    except VoiceUnavailable as error:
        code = 1011
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await websocket.send_json(
                {"type": "error", "code": error.code, "message": error.message}
            )
    except (WebSocketDisconnect, RuntimeError):
        return  # the browser went away
    finally:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await websocket.close(code=code)
