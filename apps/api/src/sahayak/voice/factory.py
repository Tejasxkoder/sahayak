from __future__ import annotations

from dataclasses import dataclass

import httpx

from sahayak.core.config import Settings
from sahayak.voice.deepgram import DeepgramSTT, DeepgramTTS
from sahayak.voice.types import SpeechToText, TextToSpeech


@dataclass(frozen=True, slots=True)
class Voice:
    """The server-side speech providers. Both are None when no key is set, and the console
    then uses the browser's own speech."""

    stt: SpeechToText | None = None
    tts: TextToSpeech | None = None

    @property
    def configured(self) -> bool:
        return self.stt is not None and self.tts is not None


def build_voice(settings: Settings, http: httpx.AsyncClient) -> Voice:
    key = settings.deepgram_api_key
    if key is None:
        return Voice()
    secret = key.get_secret_value()
    return Voice(
        stt=DeepgramSTT(api_key=secret, model=settings.deepgram_stt_model),
        tts=DeepgramTTS(api_key=secret, model=settings.deepgram_tts_model, http=http),
    )
