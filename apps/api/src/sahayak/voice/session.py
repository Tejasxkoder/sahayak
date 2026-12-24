"""One live voice conversation: the customer's speech goes to the agent, the answer comes back
as speech.

This class knows nothing about WebSockets or the database. It is given an iterator of what the
client sends, functions to send things back, and a function that runs one agent turn, so the
same logic runs in the route and in tests.

What the client sends: binary frames of 16-bit mono audio at 16 kHz, and JSON
``{"type": "interrupt"}`` (stop talking, I am speaking) or ``{"type": "end"}`` (hang up).

What it gets back, as JSON: ``ready``, ``speech_started``, ``transcript`` (interim or final),
``user_turn``, ``agent_text`` (one sentence, for captions), ``audio_start`` and ``audio_end``
around the binary frames of 16-bit audio, ``agent_done``, ``error`` and ``limit``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from sahayak.core.errors import AppError
from sahayak.core.language import detect_language
from sahayak.voice.spoken import SentenceSplitter, speakable
from sahayak.voice.types import SpeechToText, SttStream, TextToSpeech, VoiceUnavailable

log = logging.getLogger(__name__)

TokenSink = Callable[[str], Awaitable[None]]
ResetSink = Callable[[], Awaitable[None]]
# Runs one agent turn, feeding the answer to the two sinks as it arrives. Returns the status the
# conversation ends in ("open" or "needs_human").
AgentRunner = Callable[[str, TokenSink, ResetSink], Awaitable[str]]
# Records what was used and says whether the workspace is still within its daily budget.
Charge = Callable[[float, int], Awaitable[bool]]
SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendAudio = Callable[[bytes], Awaitable[None]]

INPUT_RATE = 16_000
BYTES_PER_SECOND = INPUT_RATE * 2
CHARGE_EVERY_SECONDS = 10.0
AGENT_GRACE_SECONDS = 30.0  # a turn still running when the call ends gets this long to finish


class VoiceSession:
    def __init__(
        self,
        *,
        stt: SpeechToText,
        tts: TextToSpeech,
        language: str,
        run_agent: AgentRunner,
        send_json: SendJson,
        send_audio: SendAudio,
        charge: Charge,
        max_seconds: float,
    ) -> None:
        self._stt = stt
        self._tts = tts
        self._language = language
        self._run_agent = run_agent
        self._send_json = send_json
        self._send_audio = send_audio
        self._charge = charge
        self._max_seconds = max_seconds
        self._utterances: asyncio.Queue[str] = asyncio.Queue()
        self._muted = asyncio.Event()  # set when the customer talks over the agent
        self._stop = asyncio.Event()  # set when the daily budget runs out
        self._unbilled_bytes = 0
        self._agent_task: asyncio.Task[str] | None = None

    async def run(self, incoming: AsyncIterator[bytes | dict[str, Any]]) -> None:
        stream = await self._stt.open(language=self._language, sample_rate=INPUT_RATE)
        tasks = [
            asyncio.create_task(self._read_client(incoming, stream)),
            asyncio.create_task(self._read_speech(stream)),
            asyncio.create_task(self._worker()),
            asyncio.create_task(self._stop.wait()),
        ]
        try:
            await self._send_json(
                {
                    "type": "ready",
                    "input": {"encoding": "linear16", "sample_rate": INPUT_RATE, "channels": 1},
                    "output": {"encoding": "linear16", "sample_rate": self._tts.sample_rate},
                }
            )
            async with asyncio.timeout(self._max_seconds):
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()  # raises what ended the call, if it was an error
        except TimeoutError:
            await self._send_json({"type": "limit", "reason": "session_time"})
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with contextlib.suppress(Exception):
                await stream.close()
            await self._finish_agent()
            with contextlib.suppress(Exception):
                await self._charge(self._take_unbilled_seconds(), 0)

    # ---- what the customer sends ------------------------------------------------------------

    async def _read_client(
        self, incoming: AsyncIterator[bytes | dict[str, Any]], stream: SttStream
    ) -> None:
        async for item in incoming:
            if isinstance(item, bytes):
                await stream.send(item)
                self._unbilled_bytes += len(item)
                full = self._unbilled_bytes >= CHARGE_EVERY_SECONDS * BYTES_PER_SECOND
                if full and not await self._within_budget(self._take_unbilled_seconds(), 0):
                    return
            elif item.get("type") == "interrupt":
                self._muted.set()
            elif item.get("type") == "end":
                return

    def _take_unbilled_seconds(self) -> float:
        seconds = self._unbilled_bytes / BYTES_PER_SECOND
        self._unbilled_bytes = 0
        return seconds

    async def _within_budget(self, seconds: float, characters: int) -> bool:
        if await self._charge(seconds, characters):
            return True
        await self._send_json({"type": "limit", "reason": "daily_limit"})
        self._stop.set()
        return False

    # ---- what the speech service heard ------------------------------------------------------

    async def _read_speech(self, stream: SttStream) -> None:
        async for event in stream.events():
            if event.kind == "speech_started":
                await self._send_json({"type": "speech_started"})
            elif event.kind == "interim":
                await self._send_json({"type": "transcript", "text": event.text, "final": False})
            else:
                await self._send_json({"type": "transcript", "text": event.text, "final": True})
                self._utterances.put_nowait(event.text)

    # ---- one turn at a time -----------------------------------------------------------------

    async def _worker(self) -> None:
        while True:
            await self._handle(await self._utterances.get())

    async def _handle(self, text: str) -> None:
        self._muted.clear()
        await self._send_json({"type": "user_turn", "text": text})

        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        splitter = SentenceSplitter()

        async def on_token(piece: str) -> None:
            for sentence in splitter.feed(piece):
                sentences.put_nowait(sentence)

        async def on_reset() -> None:
            splitter.reset()

        async def agent() -> str:
            try:
                return await self._run_agent(text, on_token, on_reset)
            finally:
                for sentence in splitter.flush():
                    sentences.put_nowait(sentence)
                sentences.put_nowait(None)

        # The turn runs on its own task, so cutting the agent off silences it but never throws
        # the turn away: the whole answer is still saved in the conversation.
        self._agent_task = asyncio.create_task(agent())
        while (sentence := await sentences.get()) is not None:
            if not self._muted.is_set():
                await self._say(sentence)
        try:
            status = await self._agent_task
        except AppError as error:
            await self._send_json({"type": "error", "code": error.code, "message": error.message})
            return
        except Exception:
            log.exception("voice turn failed")
            await self._send_json(
                {"type": "error", "code": "internal_error", "message": "Something went wrong."}
            )
            return
        await self._send_json(
            {"type": "agent_done", "status": status, "interrupted": self._muted.is_set()}
        )

    async def _say(self, sentence: str) -> None:
        # A language the voice cannot speak is only captioned: "browser" tells the console to
        # read it with the device's own voice instead.
        by_server = detect_language(sentence) in self._tts.languages
        await self._send_json(
            {"type": "agent_text", "text": sentence, "voice": "server" if by_server else "browser"}
        )
        spoken = speakable(sentence)
        if not by_server or not spoken or not await self._within_budget(0.0, len(spoken)):
            return
        await self._send_json(
            {"type": "audio_start", "encoding": "linear16", "sample_rate": self._tts.sample_rate}
        )
        try:
            async with contextlib.aclosing(self._tts.stream(spoken)) as audio:
                async for chunk in audio:
                    if self._muted.is_set():
                        break
                    await self._send_audio(chunk)
        except VoiceUnavailable as error:
            # The caption was already sent, so the customer can still read the answer.
            await self._send_json({"type": "error", "code": error.code, "message": error.message})
        await self._send_json({"type": "audio_end"})

    async def _finish_agent(self) -> None:
        task = self._agent_task
        if task is None or task.done():
            return
        await asyncio.wait({task}, timeout=AGENT_GRACE_SECONDS)
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
