from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from sahayak.api.deps import NowDep, SessionDep, ViewerDep
from sahayak.models import Order, OrderStatus
from sahayak.schemas.page import Page
from sahayak.schemas.store import (
    CustomerContact,
    FindingOut,
    LineDecisionOut,
    OrderDetail,
    OrderItemOut,
    OrderSummary,
    RefundOut,
    ReturnEligibilityOut,
    summarize_order,
)
from sahayak.services import orders as order_service
from sahayak.services.workspace import get_workspace

router = APIRouter(prefix="/orders", tags=["orders"])


def _detail(order: Order) -> OrderDetail:
    summary = summarize_order(order)
    return OrderDetail(
        **summary.model_dump(exclude={"customer"}),
        customer=CustomerContact.model_validate(order.customer),
        subtotal_minor=order.subtotal_minor,
        shipping_minor=order.shipping_minor,
        shipped_at=order.shipped_at,
        cancelled_at=order.cancelled_at,
        ship_city=order.ship_city,
        carrier=order.carrier,
        tracking_id=order.tracking_id,
        items=[OrderItemOut.model_validate(item) for item in order.items],
        refunds=[RefundOut.model_validate(refund) for refund in order.refunds],
        refunded_minor=order_service.counted_refunds(order),
    )


@router.get("", response_model=Page[OrderSummary], summary="Orders, newest first")
async def list_orders(
    principal: ViewerDep,
    session: SessionDep,
    status: OrderStatus | None = None,
    customer_id: uuid.UUID | None = None,
    q: str | None = Query(
        None, max_length=80, description="Order number or customer name contains"
    ),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[OrderSummary]:
    orders, total = await order_service.list_orders(
        session,
        principal.workspace_id,
        status=status,
        customer_id=customer_id,
        q=q,
        limit=limit,
        offset=offset,
    )
    return Page(items=[summarize_order(o) for o in orders], total=total, limit=limit, offset=offset)


@router.get(
    "/{order_id}", response_model=OrderDetail, summary="One order with its lines and refunds"
)
async def read_order(order_id: uuid.UUID, principal: ViewerDep, session: SessionDep) -> OrderDetail:
    return _detail(await order_service.get_order(session, principal.workspace_id, order_id))


@router.get(
    "/{order_id}/return-eligibility",
    response_model=ReturnEligibilityOut,
    summary="Can this order, or some of its lines, be returned and refunded?",
)
async def return_eligibility(
    order_id: uuid.UUID,
    principal: ViewerDep,
    session: SessionDep,
    now: NowDep,
    item_id: Annotated[
        list[uuid.UUID] | None, Query(description="Repeat to ask about several lines")
    ] = None,
) -> ReturnEligibilityOut:
    """The answer the AI agent relays. It comes from the return policy, never from a model."""
    workspace = await get_workspace(session, principal.workspace_id)
    order, decision = await order_service.check_return(
        session, workspace, order_id, item_id or [], now=now
    )
    return ReturnEligibilityOut(
        order_id=order.id,
        order_number=order.number,
        eligible=decision.eligible,
        refundable_minor=decision.refundable_minor,
        approval_required=decision.approval_required,
        auto_approve_limit_minor=workspace.auto_approve_limit_minor,
        return_window_days=workspace.return_window_days,
        window_ends_at=decision.window_ends_at,
        days_left=decision.days_left,
        currency=workspace.currency,
        findings=[FindingOut.model_validate(f) for f in decision.findings],
        lines=[LineDecisionOut.model_validate(line) for line in decision.lines],
    )
