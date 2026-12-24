from __future__ import annotations

import uuid
from functools import lru_cache
from typing import Any
from zoneinfo import available_timezones

from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import NotFound, Unprocessable
from sahayak.core.money import format_money
from sahayak.models import Workspace
from sahayak.services import audit
from sahayak.services.audit import Actor


@lru_cache
def _timezones() -> frozenset[str]:
    return frozenset(available_timezones())


async def get_workspace(session: AsyncSession, workspace_id: uuid.UUID) -> Workspace:
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None:
        raise NotFound("Workspace not found", code="workspace_not_found")
    return workspace


def _describe(field: str, before: Any, after: Any, currency: str) -> str:
    if field == "name":
        return f'renamed the workspace from "{before}" to "{after}"'
    if field == "timezone":
        return f"changed the timezone from {before} to {after}"
    if field == "auto_approve_limit_minor":
        return (
            "changed the auto-approve limit from "
            f"{format_money(before, currency)} to {format_money(after, currency)}"
        )
    if field == "return_window_days":
        return f"changed the return window from {before} to {after} days"
    return f"changed {field}"


async def update_workspace(
    session: AsyncSession, workspace_id: uuid.UUID, changes: dict[str, Any], actor: Actor
) -> Workspace:
    workspace = await get_workspace(session, workspace_id)
    timezone = changes.get("timezone")
    if timezone is not None and timezone not in _timezones():
        raise Unprocessable(
            "Unknown timezone, use an IANA name such as Asia/Kolkata",
            code="invalid_timezone",
            details={"timezone": timezone},
        )

    diff = {
        field: {"from": getattr(workspace, field), "to": value}
        for field, value in changes.items()
        if getattr(workspace, field) != value
    }
    for field, change in diff.items():
        setattr(workspace, field, change["to"])
    if diff:
        phrases = [
            _describe(field, change["from"], change["to"], workspace.currency)
            for field, change in diff.items()
        ]
        audit.record(
            session,
            workspace.id,
            actor,
            "workspace.updated",
            f"{actor.label} {'; '.join(phrases)}",
            target_type="workspace",
            target_id=workspace.id,
            details={"changes": diff},
        )
    await session.commit()
    return workspace
