from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class VoiceSessionIn(BaseModel):
    conversation_id: uuid.UUID | None = Field(
        None, description="Talk in this conversation. Leave out to start a new voice one."
    )
    customer_id: uuid.UUID | None = Field(None, description="Who is calling, if the console knows")
    language: Literal["multi", "en", "hi"] | None = Field(
        None, description="What to listen for. Leave out for the server's setting"
    )


class AudioFormat(BaseModel):
    encoding: str
    sample_rate: int
    channels: int = 1


class VoiceSessionOut(BaseModel):
    mode: Literal["deepgram", "browser"] = Field(
        description="deepgram: open the socket with the ticket. browser: use the browser's own "
        "speech and send the words with the ordinary message endpoints."
    )
    reason: Literal["ready", "not_configured", "daily_limit"]
    conversation_id: uuid.UUID
    language: str
    max_session_seconds: int
    ticket: str | None = None
    ws_path: str | None = None
    expires_in_seconds: int | None = None
    input: AudioFormat | None = None
    output: AudioFormat | None = None


class VoiceStatusOut(BaseModel):
    configured: bool
    provider: str | None
    stt_model: str | None
    stt_language: str
    tts_model: str | None
    day: date
    stt_seconds_used: float
    stt_seconds_limit: float
    tts_characters_used: int
    tts_characters_limit: int
    sessions: int
    exhausted: bool
