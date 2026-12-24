from __future__ import annotations

from fastapi import APIRouter, Query

from sahayak.api.deps import AdminDep, SessionDep
from sahayak.models import ActorType
from sahayak.schemas.audit import AuditEventOut
from sahayak.schemas.page import Page
from sahayak.services import audit as audit_service

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get(
    "", response_model=Page[AuditEventOut], summary="Who did what, newest first (admin and up)"
)
async def list_audit_events(
    principal: AdminDep,
    session: SessionDep,
    action: str | None = Query(
        None, max_length=64, description="Exact action, like member.removed"
    ),
    actor_type: ActorType | None = None,
    target_type: str | None = Query(None, max_length=40),
    target_id: str | None = Query(None, max_length=64),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[AuditEventOut]:
    events, total = await audit_service.list_events(
        session,
        principal.workspace_id,
        action=action,
        actor_type=actor_type,
        target_type=target_type,
        target_id=target_id,
        limit=limit,
        offset=offset,
    )
    items = [AuditEventOut.model_validate(event) for event in events]
    return Page(items=items, total=total, limit=limit, offset=offset)
