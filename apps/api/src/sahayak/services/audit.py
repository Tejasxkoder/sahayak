"""The audit log: who did what, and to which thing.

``record`` only adds the row to the caller's session. It does not commit. The row is saved in
the same transaction as the change it describes, so there is never a change without its record
and never a record of a change that was rolled back.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.models import ActorType, AuditEvent, Role


@dataclass(frozen=True, slots=True)
class Actor:
    """Whoever is doing the thing, as it should be written down."""

    type: ActorType
    id: str | None
    label: str  # a name to show, kept as text so it survives the person leaving
    role: Role | None = None  # only for people, and only while it matters for permissions


def record(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    actor: Actor,
    action: str,
    summary: str,
    *,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        workspace_id=workspace_id,
        actor_type=actor.type,
        actor_id=actor.id,
        actor_label=actor.label[:160],
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        summary=summary[:300],
        details=details or {},
    )
    session.add(event)
    return event


async def list_events(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    action: str | None,
    actor_type: ActorType | None,
    target_type: str | None,
    target_id: str | None,
    limit: int,
    offset: int,
) -> tuple[list[AuditEvent], int]:
    filters = [AuditEvent.workspace_id == workspace_id]
    if action:
        filters.append(AuditEvent.action == action)
    if actor_type:
        filters.append(AuditEvent.actor_type == actor_type)
    if target_type:
        filters.append(AuditEvent.target_type == target_type)
    if target_id:
        filters.append(AuditEvent.target_id == target_id)

    total = await session.scalar(select(func.count()).select_from(AuditEvent).where(*filters))
    rows = await session.scalars(
        select(AuditEvent)
        .where(*filters)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total or 0
