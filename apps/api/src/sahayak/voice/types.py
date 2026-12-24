"""What a speech provider has to do. Deepgram is the first; the browser's own speech needs no
server code, so the server side only has to know about providers that stream audio."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol

from sahayak.core.errors import AppError


class VoiceUnavailable(AppError):
    """The speech service failed, or refused the key. The text chat still works."""

    status_code = 503
    code = "voice_unavailable"


@dataclass(frozen=True, slots=True)
class SttEvent:
    """``interim`` is a guess that may change, ``final`` is a finished sentence of the
    customer's, ``speech_started`` says someone began talking (used to cut the agent off)."""

    kind: Literal["interim", "final", "speech_started"]
    text: str = ""


class SttStream(Protocol):
    async def send(self, audio: bytes) -> None: ...

    async def close(self) -> None:
        """No more audio is coming. Whatever was heard so far still arrives as ``final``."""

    def events(self) -> AsyncIterator[SttEvent]: ...


class SpeechToText(Protocol):
    name: str

    async def open(self, *, language: str, sample_rate: int = 16_000) -> SttStream: ...


class TextToSpeech(Protocol):
    name: str
    sample_rate: int  # of the 16-bit mono audio ``stream`` yields
    # What it can speak well, as ``core.language.detect_language`` names them. Sentences in any
    # other language are sent as captions for the browser to read aloud.
    languages: frozenset[str]

    def stream(self, text: str) -> AsyncIterator[bytes]: ...
