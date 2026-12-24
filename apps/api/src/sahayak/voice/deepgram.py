"""Deepgram: live speech recognition over a WebSocket and speech synthesis over HTTP.

The key is sent only from the server. The browser sends audio to this API, never to Deepgram.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from sahayak.voice.types import SttEvent, VoiceUnavailable

log = logging.getLogger(__name__)

LISTEN_URL = "wss://api.deepgram.com/v1/listen"
SPEAK_URL = "https://api.deepgram.com/v1/speak"
TTS_SAMPLE_RATE = 24_000
KEEPALIVE_SECONDS = 5.0  # Deepgram closes a stream that has been silent for about ten seconds


def _rejected(status: int) -> VoiceUnavailable:
    if status in (401, 403):
        return VoiceUnavailable(
            "Deepgram did not accept the API key, or it has no credit left",
            code="voice_key_rejected",
        )
    return VoiceUnavailable(f"Deepgram refused the request (HTTP {status})")


class DeepgramStream:
    """One live recognition. Audio goes in with ``send``, sentences come out of ``events``."""

    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws
        self._last_sent = time.monotonic()
        self._keepalive = asyncio.create_task(self._keep_alive())

    async def _keep_alive(self) -> None:
        with contextlib.suppress(ConnectionClosed, asyncio.CancelledError):
            while True:
                await asyncio.sleep(KEEPALIVE_SECONDS)
                if time.monotonic() - self._last_sent >= KEEPALIVE_SECONDS - 0.5:
                    await self._ws.send(json.dumps({"type": "KeepAlive"}))
                    self._last_sent = time.monotonic()

    async def send(self, audio: bytes) -> None:
        try:
            await self._ws.send(audio)
        except ConnectionClosed as exc:
            raise VoiceUnavailable("The speech recognition connection closed") from exc
        self._last_sent = time.monotonic()

    async def close(self) -> None:
        self._keepalive.cancel()
        with contextlib.suppress(ConnectionClosed, WebSocketException):
            await self._ws.send(json.dumps({"type": "CloseStream"}))

    async def events(self) -> AsyncIterator[SttEvent]:
        heard: list[str] = []  # finished pieces of the sentence being spoken
        try:
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    continue
                message: dict[str, Any] = json.loads(raw)
                kind = message.get("type")
                if kind == "Results":
                    alternatives = message.get("channel", {}).get("alternatives") or [{}]
                    text = (alternatives[0].get("transcript") or "").strip()
                    if message.get("is_final"):
                        if text:
                            heard.append(text)
                        if message.get("speech_final") and heard:
                            yield SttEvent("final", " ".join(heard))
                            heard.clear()
                        elif text:
                            yield SttEvent("interim", " ".join(heard))
                    elif text:
                        yield SttEvent("interim", " ".join([*heard, text]))
                elif kind == "UtteranceEnd" and heard:
                    yield SttEvent("final", " ".join(heard))
                    heard.clear()
                elif kind == "SpeechStarted":
                    yield SttEvent("speech_started")
                elif kind in ("Error", "error"):
                    log.warning("deepgram error: %s", message)
                    raise VoiceUnavailable("The speech recognition service reported an error")
        except ConnectionClosed as exc:
            if exc.rcvd is None or exc.rcvd.code != 1000:
                raise VoiceUnavailable("The speech recognition connection dropped") from exc
        finally:
            self._keepalive.cancel()
        if heard:
            yield SttEvent("final", " ".join(heard))


class DeepgramSTT:
    name = "deepgram"

    def __init__(self, *, api_key: str, model: str, url: str = LISTEN_URL) -> None:
        self._key = api_key
        self._model = model
        self._url = url

    async def open(self, *, language: str, sample_rate: int = 16_000) -> DeepgramStream:
        query = urlencode(
            {
                "model": self._model,
                "language": language,
                "encoding": "linear16",
                "sample_rate": sample_rate,
                "channels": 1,
                "interim_results": "true",
                "endpointing": 300,
                "utterance_end_ms": 1000,
                "vad_events": "true",
                "smart_format": "true",
            }
        )
        try:
            ws = await connect(
                f"{self._url}?{query}",
                additional_headers={"Authorization": f"Token {self._key}"},
                open_timeout=10,
                max_size=None,
            )
        except InvalidStatus as exc:
            raise _rejected(exc.response.status_code) from exc
        except (OSError, TimeoutError, WebSocketException) as exc:
            raise VoiceUnavailable("Could not reach the speech recognition service") from exc
        return DeepgramStream(ws)


class DeepgramTTS:
    name = "deepgram"
    sample_rate = TTS_SAMPLE_RATE
    languages = frozenset({"en"})  # the Aura voices; none of them speaks Hindi

    def __init__(
        self, *, api_key: str, model: str, http: httpx.AsyncClient, url: str = SPEAK_URL
    ) -> None:
        self._key = api_key
        self._model = model
        self._http = http
        self._url = url

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        """Raw 16-bit audio as it is made. Every piece holds whole samples."""
        params = {
            "model": self._model,
            "encoding": "linear16",
            "sample_rate": self.sample_rate,
            "container": "none",
        }
        try:
            async with self._http.stream(
                "POST",
                self._url,
                params=params,
                headers={"Authorization": f"Token {self._key}"},
                json={"text": text},
                timeout=httpx.Timeout(20.0, connect=5.0),
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _rejected(response.status_code)
                pending = b""
                async for chunk in response.aiter_bytes():
                    data = pending + chunk
                    whole = len(data) - len(data) % 2
                    pending = data[whole:]
                    if whole:
                        yield data[:whole]
        except httpx.HTTPError as exc:
            raise VoiceUnavailable("Could not reach the speech service") from exc
