"""The daily voice budget of a workspace."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sahayak.core.config import Settings
from sahayak.models import Workspace
from sahayak.models.voice import VoiceUsage


@dataclass(frozen=True, slots=True)
class Budget:
    """What a workspace has used today and what it may still use."""

    day: date
    stt_seconds_used: float
    stt_seconds_limit: float
    tts_characters_used: int
    tts_characters_limit: int
    sessions: int

    @property
    def stt_seconds_left(self) -> float:
        return max(0.0, self.stt_seconds_limit - self.stt_seconds_used)

    @property
    def tts_characters_left(self) -> int:
        return max(0, self.tts_characters_limit - self.tts_characters_used)

    @property
    def exhausted(self) -> bool:
        return self.stt_seconds_left <= 0 or self.tts_characters_left <= 0


def workspace_day(workspace: Workspace, now: datetime) -> date:
    """The workspace's own calendar day, so the cap resets at its midnight, not UTC's."""
    return now.astimezone(ZoneInfo(workspace.timezone)).date()


def _budget(settings: Settings, day: date, row: VoiceUsage | None) -> Budget:
    return Budget(
        day=day,
        stt_seconds_used=row.stt_seconds if row else 0.0,
        stt_seconds_limit=settings.voice_daily_minutes * 60.0,
        tts_characters_used=row.tts_characters if row else 0,
        tts_characters_limit=settings.voice_daily_tts_characters,
        sessions=row.sessions if row else 0,
    )


async def _row(session: AsyncSession, workspace_id: uuid.UUID, day: date) -> VoiceUsage | None:
    return await session.scalar(
        select(VoiceUsage).where(VoiceUsage.workspace_id == workspace_id, VoiceUsage.day == day)
    )


async def budget_today(
    session: AsyncSession, workspace: Workspace, settings: Settings, now: datetime
) -> Budget:
    day = workspace_day(workspace, now)
    return _budget(settings, day, await _row(session, workspace.id, day))


async def charge(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    workspace_id: uuid.UUID,
    day: date,
    *,
    stt_seconds: float = 0.0,
    tts_characters: int = 0,
    sessions: int = 0,
) -> Budget:
    """Add to today's usage and return what is left. Adds in SQL, so two calls at the same time
    both count."""
    async with sessionmaker() as session:
        row = await _row(session, workspace_id, day)
        if row is None:
            try:
                async with session.begin_nested():
                    row = VoiceUsage(workspace_id=workspace_id, day=day)
                    session.add(row)
                    await session.flush()
            except IntegrityError:  # another call made today's row first
                row = await _row(session, workspace_id, day)
        assert row is not None
        await session.execute(
            update(VoiceUsage)
            .where(VoiceUsage.id == row.id)
            .values(
                stt_seconds=VoiceUsage.stt_seconds + stt_seconds,
                tts_characters=VoiceUsage.tts_characters + tts_characters,
                sessions=VoiceUsage.sessions + sessions,
            )
        )
        await session.commit()
        await session.refresh(row)
        return _budget(settings, day, row)
