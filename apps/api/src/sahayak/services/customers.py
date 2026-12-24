from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, selectinload

from sahayak.core.errors import NotFound
from sahayak.models import Customer, Language, Order, OrderStatus


@dataclass(frozen=True, slots=True)
class CustomerRow:
    customer: Customer
    orders_count: int
    lifetime_value_minor: int


def escape_like(value: str) -> str:
    """Make ``%`` and ``_`` in a search box mean themselves, not wildcards."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _stats(workspace_id: uuid.UUID):  # type: ignore[no-untyped-def]
    return (
        select(
            Order.customer_id.label("customer_id"),
            func.count(Order.id).label("orders_count"),
            func.coalesce(func.sum(Order.total_minor), 0).label("lifetime_value"),
        )
        .where(Order.workspace_id == workspace_id, Order.status != OrderStatus.cancelled)
        .group_by(Order.customer_id)
        .subquery()
    )


def _row_query(workspace_id: uuid.UUID):  # type: ignore[no-untyped-def]
    stats = _stats(workspace_id)
    return select(
        Customer,
        func.coalesce(stats.c.orders_count, 0),
        func.coalesce(stats.c.lifetime_value, 0),
    ).outerjoin(stats, stats.c.customer_id == Customer.id)


async def list_customers(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    q: str | None,
    language: Language | None,
    limit: int,
    offset: int,
) -> tuple[list[CustomerRow], int]:
    filters = [Customer.workspace_id == workspace_id]
    if language:
        filters.append(Customer.language == language)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                Customer.name.ilike(pattern, escape="\\"),
                Customer.email.ilike(pattern, escape="\\"),
                Customer.phone.ilike(pattern, escape="\\"),
            )
        )

    total = await session.scalar(select(func.count()).select_from(Customer).where(*filters))
    rows = await session.execute(
        _row_query(workspace_id)
        .where(*filters)
        .order_by(Customer.name, Customer.id)
        .limit(limit)
        .offset(offset)
    )
    return [CustomerRow(c, int(count), int(value)) for c, count, value in rows.all()], total or 0


async def get_customer(
    session: AsyncSession, workspace_id: uuid.UUID, customer_id: uuid.UUID
) -> tuple[CustomerRow, list[Order]]:
    row = (
        await session.execute(
            _row_query(workspace_id).where(
                Customer.workspace_id == workspace_id, Customer.id == customer_id
            )
        )
    ).first()
    if row is None:
        raise NotFound("Customer not found", code="customer_not_found")

    recent = await session.scalars(
        select(Order)
        .join(Customer, Customer.id == Order.customer_id)
        .where(Order.workspace_id == workspace_id, Order.customer_id == customer_id)
        .options(contains_eager(Order.customer), selectinload(Order.items))
        .order_by(Order.placed_at.desc(), Order.id.desc())
        .limit(5)
    )
    customer, count, value = row
    return CustomerRow(customer, int(count), int(value)), list(recent)


async def find_by_email(
    session: AsyncSession, workspace_id: uuid.UUID, email: str
) -> Customer | None:
    return await session.scalar(
        select(Customer).where(
            Customer.workspace_id == workspace_id, func.lower(Customer.email) == email.lower()
        )
    )
