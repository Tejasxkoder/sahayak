from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from sahayak.api.deps import AgentDep, NowDep, SessionDep, ViewerDep
from sahayak.models import RefundStatus
from sahayak.schemas.page import Page
from sahayak.schemas.refund import DecisionIn, RefundRowOut, refund_out
from sahayak.services import refunds as refund_service
from sahayak.services.workspace import get_workspace

router = APIRouter(prefix="/refunds", tags=["refunds"])


@router.get("", response_model=Page[RefundRowOut], summary="Refunds, newest first")
async def list_refunds(
    principal: ViewerDep,
    session: SessionDep,
    status: Annotated[
        RefundStatus | None, Query(description="pending_approval is the queue for a person")
    ] = None,
    order_id: uuid.UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[RefundRowOut]:
    rows, total = await refund_service.list_refunds(
        session,
        principal.workspace_id,
        status=status,
        order_id=order_id,
        limit=limit,
        offset=offset,
    )
    return Page(items=[refund_out(r) for r in rows], total=total, limit=limit, offset=offset)


@router.get("/{refund_id}", response_model=RefundRowOut, summary="One refund")
async def read_refund(
    refund_id: uuid.UUID, principal: ViewerDep, session: SessionDep
) -> RefundRowOut:
    row = await refund_service.get_refund_row(session, principal.workspace_id, refund_id)
    return refund_out(row)


async def _decide(
    refund_id: uuid.UUID,
    body: DecisionIn | None,
    principal: AgentDep,
    session: SessionDep,
    now: NowDep,
    *,
    approve: bool,
) -> RefundRowOut:
    workspace = await get_workspace(session, principal.workspace_id)
    await refund_service.decide(
        session,
        workspace,
        refund_id,
        approve=approve,
        note=body.note if body else None,
        actor=principal.actor,
        now=now,
    )
    await session.commit()
    row = await refund_service.get_refund_row(session, principal.workspace_id, refund_id)
    return refund_out(row)


@router.post(
    "/{refund_id}/approve",
    response_model=RefundRowOut,
    summary="Approve a refund that is waiting for a person",
)
async def approve_refund(
    refund_id: uuid.UUID,
    principal: AgentDep,
    session: SessionDep,
    now: NowDep,
    body: DecisionIn | None = None,
) -> RefundRowOut:
    """The refund is recorded as processed and the customer is told in their conversation.
    Approving again changes nothing. Approving a refund that was rejected is a 409."""
    return await _decide(refund_id, body, principal, session, now, approve=True)


@router.post(
    "/{refund_id}/reject",
    response_model=RefundRowOut,
    summary="Reject a refund that is waiting for a person",
)
async def reject_refund(
    refund_id: uuid.UUID,
    principal: AgentDep,
    session: SessionDep,
    now: NowDep,
    body: DecisionIn | None = None,
) -> RefundRowOut:
    """The customer is told in their conversation, with the note as the reason. Rejecting again
    changes nothing. Rejecting a refund that was already approved is a 409."""
    return await _decide(refund_id, body, principal, session, now, approve=False)
