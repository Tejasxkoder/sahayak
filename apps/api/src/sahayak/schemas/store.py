"""What the API says about customers, orders and returns."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from sahayak.domain.returns import Code
from sahayak.models import (
    ActorType,
    Language,
    Order,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    RefundStatus,
)


class CustomerRef(BaseModel):
    id: uuid.UUID
    name: str


class CustomerContact(CustomerRef):
    model_config = ConfigDict(from_attributes=True)

    email: str | None
    phone: str | None
    language: Language
    city: str | None


class CustomerOut(CustomerContact):
    created_at: datetime
    # Cancelled orders are left out of both numbers.
    orders_count: int
    lifetime_value_minor: int


class OrderSummary(BaseModel):
    id: uuid.UUID
    number: str
    status: OrderStatus
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    total_minor: int
    items_count: int  # units, so two shirts and a belt is 3
    first_item_name: str | None
    placed_at: datetime
    delivered_at: datetime | None
    customer: CustomerRef


class CustomerDetail(CustomerOut):
    recent_orders: list[OrderSummary]


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    sku: str
    name: str
    size: str | None
    quantity: int
    unit_price_minor: int
    line_total_minor: int
    returnable: bool
    non_returnable_reason: str | None


class RefundOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_item_id: uuid.UUID
    amount_minor: int
    reason: str
    status: RefundStatus
    requested_by: ActorType
    created_at: datetime
    decided_at: datetime | None


class OrderDetail(OrderSummary):
    customer: CustomerContact
    subtotal_minor: int
    shipping_minor: int
    shipped_at: datetime | None
    cancelled_at: datetime | None
    ship_city: str | None
    carrier: str | None
    tracking_id: str | None
    items: list[OrderItemOut]
    refunds: list[RefundOut]
    # Pending, approved and processed refunds. A rejected one never moved money.
    refunded_minor: int


class FindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: Code
    message: str
    item_id: uuid.UUID | None


class LineDecisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: uuid.UUID
    name: str
    eligible: bool
    refundable_minor: int
    findings: list[FindingOut]


class ReturnEligibilityOut(BaseModel):
    order_id: uuid.UUID
    order_number: str
    eligible: bool
    refundable_minor: int
    approval_required: bool
    auto_approve_limit_minor: int
    return_window_days: int
    window_ends_at: datetime | None
    days_left: int | None
    currency: str
    findings: list[FindingOut]
    lines: list[LineDecisionOut]


class DemoDataOut(BaseModel):
    customers: int
    products: int
    orders: int
    refunds: int


def summarize_order(order: Order) -> OrderSummary:
    """Needs ``order.items`` and ``order.customer`` to be loaded."""
    return OrderSummary(
        id=order.id,
        number=order.number,
        status=order.status,
        payment_method=order.payment_method,
        payment_status=order.payment_status,
        total_minor=order.total_minor,
        items_count=sum(item.quantity for item in order.items),
        first_item_name=order.items[0].name if order.items else None,
        placed_at=order.placed_at,
        delivered_at=order.delivered_at,
        customer=CustomerRef(id=order.customer.id, name=order.customer.name),
    )
