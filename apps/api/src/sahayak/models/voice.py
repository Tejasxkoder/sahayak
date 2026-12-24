from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, Float, ForeignKey, Integer, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, IdMixin


class VoiceUsage(IdMixin, Base):
    """What one workspace used of the paid speech service on one day (the workspace's own day).

    Deepgram bills the audio streamed to it and the characters it speaks, so these two numbers
    are what the daily cap is checked against."""

    __tablename__ = "voice_usage"
    __table_args__ = (UniqueConstraint("workspace_id", "day", name="uq_voice_usage_day"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    day: Mapped[date] = mapped_column(Date)
    stt_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    tts_characters: Mapped[int] = mapped_column(Integer, default=0)
    sessions: Mapped[int] = mapped_column(Integer, default=0)
