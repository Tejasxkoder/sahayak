"""Voice: the text shaping, the call orchestrator (with fake speech services), the Deepgram
adapters (against fake servers), the ticket, the daily budget and the HTTP endpoints."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import websockets
from fastapi import FastAPI

from sahayak.agent.prompts import build_system_prompt
from sahayak.api.deps import get_now
from sahayak.core.config import Settings
from sahayak.core.security import TokenError, TokenExpired
from sahayak.main import create_app
from sahayak.models import Channel
from sahayak.services import voice as voice_service
from sahayak.voice import SttEvent, Voice, VoiceUnavailable
from sahayak.voice.deepgram import DeepgramSTT, DeepgramTTS
from sahayak.voice.session import VoiceSession
from sahayak.voice.spoken import SentenceSplitter, speakable
from sahayak.voice.ticket import create_ticket, read_ticket
from support import API, NOW, add_member, bearer, client_for, login, register

# ---- text shaping ----------------------------------------------------------------------------


def test_speakable_drops_what_cannot_be_said() -> None:
    text = "**Your refund** is on its way [1]. See https://stylenest.in/returns for more."
    assert speakable(text) == "Your refund is on its way. See for more."


def test_speakable_spells_order_numbers_and_emails() -> None:
    assert speakable("Order SN-48213") == "Order S N 4 8 2 1 3"
    assert speakable("write to help@stylenest.in") == "write to help at stylenest dot in"


def test_speakable_says_rupees_in_the_customers_language() -> None:
    assert speakable("Total ₹2,499.00") == "Total 2,499 rupees"
    assert "रुपये" in speakable("आपका रिफंड ₹1,200 है")


def test_sentence_splitter_cuts_at_sentence_ends_and_keeps_the_tail() -> None:
    splitter = SentenceSplitter()
    out: list[str] = []
    for piece in ["Your order has shipped. It should arr", "ive on Friday! Anything el", "se?"]:
        out += splitter.feed(piece)
    out += splitter.flush()
    assert out == ["Your order has shipped.", "It should arrive on Friday!", "Anything else?"]


def test_sentence_splitter_joins_tiny_pieces_and_resets() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("Ok. Sure. ") == []  # too short to be worth a separate breath
    assert splitter.flush() == ["Ok. Sure."]
    splitter.feed("Half a sentence that was thrown away")
    splitter.reset()
    assert splitter.flush() == []


# ---- the call, with fake speech services -----------------------------------------------------


class FakeStream:
    def __init__(self, script: list[SttEvent]) -> None:
        self.script = script
        self.heard = 0
        self.closed = False
        self._go = asyncio.Event()
        self._hung_up = asyncio.Event()

    async def send(self, audio: bytes) -> None:
        self.heard += len(audio)
        self._go.set()

    async def close(self) -> None:
        self.closed = True
        self._go.set()
        self._hung_up.set()

    async def events(self) -> AsyncIterator[SttEvent]:
        await self._go.wait()
        for event in self.script:
            yield event
        await self._hung_up.wait()


class FakeSTT:
    name = "fake"

    def __init__(self, script: list[SttEvent]) -> None:
        self.stream = FakeStream(script)

    async def open(self, *, language: str, sample_rate: int = 16_000) -> FakeStream:
        return self.stream


class FakeTTS:
    name = "fake"
    sample_rate = 24_000
    languages = frozenset({"en"})

    def __init__(self, *, fail: bool = False, delay: float = 0.0) -> None:
        self.said: list[str] = []
        self.fail = fail
        self.delay = delay

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        self.said.append(text)
        if self.fail:
            raise VoiceUnavailable("speech service is down")
        await asyncio.sleep(self.delay)
        yield b"\x01\x00" * 4
        yield b"\x02\x00" * 4


class Call:
    """A VoiceSession wired to fakes, with everything it sent kept for the test to look at."""

    def __init__(
        self,
        script: list[SttEvent],
        *,
        tts: FakeTTS | None = None,
        answer: str = "Your order has shipped. It arrives on Friday.",
        allow: int | None = None,
        max_seconds: float = 5,
    ) -> None:
        self.stt = FakeSTT(script)
        self.tts = tts or FakeTTS()
        self.json: list[dict[str, Any]] = []
        self.audio: list[bytes] = []
        self.charges: list[tuple[float, int]] = []
        self.asked: list[str] = []
        self._allow = allow
        self._answer = answer

        async def run_agent(text: str, on_token: Any, on_reset: Any) -> str:
            self.asked.append(text)
            for word in self._answer.split(" "):
                await on_token(word + " ")
            return "open"

        async def send_json(data: dict[str, Any]) -> None:
            self.json.append(data)

        async def send_audio(chunk: bytes) -> None:
            self.audio.append(chunk)

        async def charge(seconds: float, characters: int) -> bool:
            self.charges.append((seconds, characters))
            used = sum(c for _, c in self.charges)
            return self._allow is None or used <= self._allow

        self.session = VoiceSession(
            stt=self.stt,
            tts=self.tts,
            language="multi",
            run_agent=run_agent,
            send_json=send_json,
            send_audio=send_audio,
            charge=charge,
            max_seconds=max_seconds,
        )

    @property
    def types(self) -> list[str]:
        return [m["type"] for m in self.json]

    async def talk(self, *messages: bytes | dict[str, Any] | float, then_wait: float = 0.3) -> None:
        """Send audio and commands; a number is a pause, in seconds."""

        async def incoming() -> AsyncIterator[bytes | dict[str, Any]]:
            for message in messages:
                if isinstance(message, float):
                    await asyncio.sleep(message)
                else:
                    yield message
            await asyncio.sleep(then_wait)  # let the answer play before hanging up
            yield {"type": "end"}

        await asyncio.wait_for(self.session.run(incoming()), timeout=10)


async def test_a_call_goes_from_speech_to_answer_to_audio() -> None:
    call = Call([SttEvent("interim", "where is"), SttEvent("final", "where is my order")])
    await call.talk(b"\x00" * 3200)

    assert call.asked == ["where is my order"]
    assert call.types[0] == "ready"
    assert call.types.index("user_turn") < call.types.index("audio_start")
    assert [m["text"] for m in call.json if m["type"] == "agent_text"] == [
        "Your order has shipped.",
        "It arrives on Friday.",
    ]
    assert call.tts.said == ["Your order has shipped.", "It arrives on Friday."]
    assert len(call.audio) == 4
    assert call.json[-1] == {"type": "agent_done", "status": "open", "interrupted": False}
    assert call.stt.stream.closed
    assert call.stt.stream.heard == 3200


async def test_talking_over_the_agent_mutes_the_speech_but_not_the_answer() -> None:
    call = Call([SttEvent("final", "hello")], tts=FakeTTS(delay=0.3))
    await call.talk(b"\x00" * 3200, 0.1, {"type": "interrupt"}, then_wait=0.6)

    done = call.json[-1]
    assert done["type"] == "agent_done"
    assert done["interrupted"] is True
    assert call.audio == []  # nothing was played once the customer spoke
    assert call.tts.said == ["Your order has shipped."]  # and the next sentence was not started
    assert call.asked == ["hello"]  # the turn still ran to the end and was saved


async def test_running_out_of_budget_says_so_and_ends_the_call() -> None:
    call = Call(
        [SttEvent("final", "hello")], allow=30
    )  # the first sentence (23 characters) fits, the second does not
    await call.talk(b"\x00" * 3200, then_wait=1)

    assert {"type": "limit", "reason": "daily_limit"} in call.json
    assert call.tts.said == ["Your order has shipped."]


async def test_a_language_the_voice_cannot_speak_is_left_to_the_browser() -> None:
    call = Call([SttEvent("final", "hello")], answer="आपका ऑर्डर शिप हो गया है।")
    await call.talk(b"\x00" * 3200)

    captions = [m for m in call.json if m["type"] == "agent_text"]
    assert captions and all(m["voice"] == "browser" for m in captions)
    assert call.tts.said == [] and call.audio == []
    assert call.json[-1]["type"] == "agent_done"


async def test_a_speech_failure_keeps_the_caption_and_reports_the_error() -> None:
    call = Call([SttEvent("final", "hello")], tts=FakeTTS(fail=True))
    await call.talk(b"\x00" * 3200)

    assert "agent_text" in call.types
    errors = [m for m in call.json if m["type"] == "error"]
    assert errors and errors[0]["code"] == "voice_unavailable"
    assert call.audio == []


async def test_a_call_ends_at_the_session_limit() -> None:
    call = Call([], max_seconds=0.2)

    async def silence() -> AsyncIterator[bytes | dict[str, Any]]:
        await asyncio.sleep(5)
        yield b""

    await asyncio.wait_for(call.session.run(silence()), timeout=5)
    assert {"type": "limit", "reason": "session_time"} in call.json


# ---- Deepgram adapters, against fakes --------------------------------------------------------


async def test_deepgram_tts_yields_whole_samples_and_names_a_bad_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Token good-key"
        assert request.url.params["encoding"] == "linear16"
        return httpx.Response(200, content=b"\x01\x00" * 1001)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        tts = DeepgramTTS(api_key="good-key", model="aura-2-thalia-en", http=http)
        chunks = [c async for c in tts.stream("hello")]
        assert b"".join(chunks) == b"\x01\x00" * 1001
        assert all(len(c) % 2 == 0 for c in chunks)

        rejected = DeepgramTTS(
            api_key="wrong",
            model="aura-2-thalia-en",
            http=httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"err": "x"}))
            ),
        )
        with pytest.raises(VoiceUnavailable) as error:
            _ = [c async for c in rejected.stream("hello")]
        assert error.value.code == "voice_key_rejected"


async def test_deepgram_stt_turns_results_into_events() -> None:
    seen: dict[str, Any] = {}

    async def server(ws: Any) -> None:
        seen["path"] = ws.request.path
        seen["auth"] = ws.request.headers["Authorization"]
        await ws.recv()  # the first audio frame
        await ws.send(json.dumps({"type": "SpeechStarted"}))
        await ws.send(
            json.dumps(
                {
                    "type": "Results",
                    "is_final": False,
                    "speech_final": False,
                    "channel": {"alternatives": [{"transcript": "where is"}]},
                }
            )
        )
        for text, speech_final in (("where is my", False), ("order", True)):
            await ws.send(
                json.dumps(
                    {
                        "type": "Results",
                        "is_final": True,
                        "speech_final": speech_final,
                        "channel": {"alternatives": [{"transcript": text}]},
                    }
                )
            )
        await asyncio.sleep(0.2)

    async with websockets.serve(server, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        stt = DeepgramSTT(api_key="k", model="nova-3", url=f"ws://127.0.0.1:{port}/v1/listen")
        stream = await stt.open(language="multi", sample_rate=16_000)
        await stream.send(b"\x00" * 3200)
        events: list[SttEvent] = []
        async for event in stream.events():
            events.append(event)
            if event.kind == "final":
                break
        await stream.close()

    kinds = [e.kind for e in events]
    assert kinds[0] == "speech_started" and kinds[-1] == "final" and "interim" in kinds
    assert events[-1].text == "where is my order"
    assert seen["auth"] == "Token k"
    assert "model=nova-3" in seen["path"]
    assert "language=multi" in seen["path"]
    assert "sample_rate=16000" in seen["path"]


# ---- ticket and budget -----------------------------------------------------------------------


def test_ticket_roundtrip_expiry_and_type(settings: Settings) -> None:
    import uuid

    ids = {k: uuid.uuid4() for k in ("user_id", "workspace_id", "conversation_id")}
    token = create_ticket(settings, language="hi", now=NOW, **ids)
    with pytest.raises(TokenExpired):
        read_ticket(settings, token)  # NOW is long ago

    now = datetime.now(UTC)
    ticket = read_ticket(settings, create_ticket(settings, language="hi", now=now, **ids))
    assert (ticket.user_id, ticket.workspace_id, ticket.conversation_id, ticket.language) == (
        ids["user_id"],
        ids["workspace_id"],
        ids["conversation_id"],
        "hi",
    )
    with pytest.raises(TokenExpired):
        read_ticket(
            settings, create_ticket(settings, language="hi", now=now - timedelta(minutes=5), **ids)
        )
    with pytest.raises(TokenError):
        read_ticket(settings, "not-a-ticket")


async def test_a_login_token_is_not_a_voice_ticket(
    app: FastAPI, settings: Settings, store: dict[str, dict[str, Any]]
) -> None:
    with pytest.raises(TokenError):
        read_ticket(settings, store["agent"]["access_token"])


async def test_charges_add_up_per_workspace_day(
    app: FastAPI, settings: Settings, store: Any
) -> None:
    from sqlalchemy import select

    from sahayak.models import Workspace

    sm = app.state.sessionmaker
    async with sm() as session:
        workspace = (await session.scalars(select(Workspace))).one()
    day = voice_service.workspace_day(workspace, NOW)
    await voice_service.charge(sm, settings, workspace.id, day, sessions=1)
    first = await voice_service.charge(
        sm, settings, workspace.id, day, stt_seconds=90, tts_characters=100
    )
    budget = await voice_service.charge(
        sm, settings, workspace.id, day, stt_seconds=10, tts_characters=50
    )
    assert (budget.sessions, budget.stt_seconds_used, budget.tts_characters_used) == (1, 100, 150)
    assert first.stt_seconds_used == 90
    assert not budget.exhausted

    over = await voice_service.charge(
        sm, settings, workspace.id, day, stt_seconds=settings.voice_daily_minutes * 60
    )
    assert over.exhausted


# ---- HTTP endpoints --------------------------------------------------------------------------


def _voice_app(settings: Settings, engine: Any) -> FastAPI:
    return create_app(settings, engine=engine, voice=Voice(stt=FakeSTT([]), tts=FakeTTS()))


@asynccontextmanager
async def signed_in(app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, Any]]]:
    """A client for ``app`` and a workspace with example data and one member per role."""
    async with client_for(app) as client:
        team = {"owner": await register(client)}
        for role in ("admin", "agent", "viewer"):
            await add_member(client, team["owner"], f"{role}@stylenest.in", role)
            team[role] = await login(client, f"{role}@stylenest.in")
        app.dependency_overrides[get_now] = lambda: NOW
        demo = await client.post(f"{API}/workspace/demo-data", headers=bearer(team["owner"]))
        assert demo.status_code == 201, demo.text
        yield client, team


async def test_without_a_key_the_session_points_to_browser_speech(
    client: httpx.AsyncClient, store: dict[str, dict[str, Any]]
) -> None:
    response = await client.post(f"{API}/voice/sessions", json={}, headers=bearer(store["agent"]))
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["mode"], body["reason"], body["ticket"]) == ("browser", "not_configured", None)

    status = await client.get(f"{API}/voice/status", headers=bearer(store["viewer"]))
    assert status.status_code == 200
    assert status.json()["configured"] is False


async def test_with_a_key_the_session_hands_out_a_ticket_for_a_voice_conversation(
    settings: Settings, engine: Any
) -> None:
    app = _voice_app(settings, engine)
    async with signed_in(app) as (client, team):
        response = await client.post(
            f"{API}/voice/sessions", json={}, headers=bearer(team["agent"])
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["mode"] == "deepgram" and body["reason"] == "ready"
        assert body["ws_path"] == "/api/v1/voice/ws"
        assert body["input"]["sample_rate"] == 16_000
        ticket = read_ticket(settings, body["ticket"])
        assert str(ticket.conversation_id) == body["conversation_id"]

        conversation = await client.get(
            f"{API}/conversations/{body['conversation_id']}", headers=bearer(team["agent"])
        )
        assert conversation.json()["channel"] == "voice"

        # A viewer may look, but not start a call.
        denied = await client.post(f"{API}/voice/sessions", json={}, headers=bearer(team["viewer"]))
        assert denied.status_code == 403


async def test_once_the_day_is_used_up_the_session_falls_back_to_the_browser(
    settings: Settings, engine: Any
) -> None:
    app = _voice_app(settings, engine)
    async with signed_in(app) as (client, team):
        sm = app.state.sessionmaker
        from sqlalchemy import select

        from sahayak.models import Workspace

        async with sm() as session:
            workspace = (await session.scalars(select(Workspace))).one()
        await voice_service.charge(
            sm,
            settings,
            workspace.id,
            voice_service.workspace_day(workspace, NOW),
            stt_seconds=settings.voice_daily_minutes * 60,
        )
        response = await client.post(
            f"{API}/voice/sessions", json={}, headers=bearer(team["agent"])
        )
        assert response.json()["mode"] == "browser"
        assert response.json()["reason"] == "daily_limit"
        status = await client.get(f"{API}/voice/status", headers=bearer(team["viewer"]))
        assert status.json()["exhausted"] is True


def test_the_spoken_rules_are_only_in_the_voice_prompt() -> None:
    import uuid

    from sahayak.models import Workspace

    workspace = Workspace(
        id=uuid.uuid4(),
        name="StyleNest",
        slug="stylenest",
        currency="INR",
        timezone="Asia/Kolkata",
        auto_approve_limit_minor=200_000,
        return_window_days=10,
    )
    spoken = build_system_prompt(workspace, None, NOW, Channel.voice)
    typed = build_system_prompt(workspace, None, NOW, Channel.chat)
    assert "spoken" in spoken.lower() and "spoken" not in typed.lower()


# ---- the socket turns the wrong visitors away before it accepts them ---------------------------


def _refused(app: FastAPI, url: str, **headers: str) -> int:
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    client = TestClient(app)
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect(url, headers=headers),
    ):
        pass
    return closed.value.code


def test_the_socket_refuses_a_bad_ticket_a_foreign_page_and_a_missing_key(
    settings: Settings, engine: Any
) -> None:
    import uuid

    ids = {k: uuid.uuid4() for k in ("user_id", "workspace_id", "conversation_id")}
    good = create_ticket(settings, language="en", now=datetime.now(UTC), **ids)

    configured = _voice_app(settings, engine)
    assert _refused(configured, "/api/v1/voice/ws?ticket=nope") == 4401
    assert (
        _refused(configured, f"/api/v1/voice/ws?ticket={good}", origin="https://evil.example")
        == 4403
    )

    unconfigured = create_app(settings, engine=engine)
    assert _refused(unconfigured, f"/api/v1/voice/ws?ticket={good}") == 4503
