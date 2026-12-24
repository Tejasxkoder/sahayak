from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, selectinload

from sahayak.core.errors import NotFound
from sahayak.domain.returns import Decision, LineInput, OrderInput, PolicyInput, evaluate_return
from sahayak.models import Customer, Order, OrderStatus, RefundStatus, Workspace
from sahayak.services.customers import escape_like


async def list_orders(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    status: OrderStatus | None,
    customer_id: uuid.UUID | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[Order], int]:
    filters = [Order.workspace_id == workspace_id]
    if status:
        filters.append(Order.status == status)
    if customer_id:
        filters.append(Order.customer_id == customer_id)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                Order.number.ilike(pattern, escape="\\"),
                Customer.name.ilike(pattern, escape="\\"),
            )
        )

    join = Customer.id == Order.customer_id
    total = await session.scalar(
        select(func.count()).select_from(Order).join(Customer, join).where(*filters)
    )
    rows = await session.scalars(
        select(Order)
        .join(Customer, join)
        .where(*filters)
        .options(contains_eager(Order.customer), selectinload(Order.items))
        .order_by(Order.placed_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total or 0


async def get_order(session: AsyncSession, workspace_id: uuid.UUID, order_id: uuid.UUID) -> Order:
    order = await session.scalar(
        select(Order)
        .join(Customer, Customer.id == Order.customer_id)
        .where(Order.workspace_id == workspace_id, Order.id == order_id)
        .options(
            contains_eager(Order.customer),
            selectinload(Order.items),
            selectinload(Order.refunds),
        )
    )
    if order is None:
        raise NotFound("Order not found", code="order_not_found")
    return order


async def find_order_by_number(
    session: AsyncSession, workspace_id: uuid.UUID, number: str
) -> Order | None:
    """The order with this number, or None. Numbers are unique inside one workspace."""
    return await session.scalar(
        select(Order)
        .join(Customer, Customer.id == Order.customer_id)
        .where(Order.workspace_id == workspace_id, Order.number == number)
        .options(
            contains_eager(Order.customer),
            selectinload(Order.items),
            selectinload(Order.refunds),
        )
    )


def counted_refunds(order: Order) -> int:
    """Money already refunded or on its way. A rejected refund never moved any."""
    return sum(r.amount_minor for r in order.refunds if r.status is not RefundStatus.rejected)


async def check_return(
    session: AsyncSession,
    workspace: Workspace,
    order_id: uuid.UUID,
    item_ids: list[uuid.UUID],
    *,
    now: datetime,
) -> tuple[Order, Decision]:
    """Ask the return policy about an order, using the workspace's own limits."""
    order = await get_order(session, workspace.id, order_id)

    refunded: dict[uuid.UUID, int] = defaultdict(int)
    for refund in order.refunds:
        if refund.status is not RefundStatus.rejected:
            refunded[refund.order_item_id] += refund.amount_minor

    decision = evaluate_return(
        OrderInput(
            number=order.number,
            status=order.status,
            payment_status=order.payment_status,
            delivered_at=order.delivered_at,
            lines=tuple(
                LineInput(
                    id=item.id,
                    name=item.name,
                    line_total_minor=item.line_total_minor,
                    returnable=item.returnable,
                    non_returnable_reason=item.non_returnable_reason,
                    refunded_minor=refunded[item.id],
                )
                for item in order.items
            ),
        ),
        PolicyInput(
            return_window_days=workspace.return_window_days,
            auto_approve_limit_minor=workspace.auto_approve_limit_minor,
            currency=workspace.currency,
            timezone=workspace.timezone,
        ),
        now=now,
        item_ids=item_ids,
    )
    return order, decision
