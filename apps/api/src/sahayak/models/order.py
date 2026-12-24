from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sahayak.db.base import Base, CreatedAtMixin, IdMixin
from sahayak.db.types import UTCDateTime, str_enum

if TYPE_CHECKING:
    from sahayak.models.customer import Customer
    from sahayak.models.refund import Refund


class OrderStatus(enum.StrEnum):
    placed = "placed"
    packed = "packed"
    shipped = "shipped"
    delivered = "delivered"
    cancelled = "cancelled"


class PaymentMethod(enum.StrEnum):
    cod = "cod"  # cash on delivery
    upi = "upi"
    card = "card"
    netbanking = "netbanking"


class PaymentStatus(enum.StrEnum):
    pending = "pending"
    paid = "paid"
    failed = "failed"


class Order(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number", name="uq_orders_workspace_number"),
        CheckConstraint("subtotal_minor >= 0 AND shipping_minor >= 0", name="amounts_not_negative"),
        CheckConstraint(
            "total_minor = subtotal_minor + shipping_minor", name="total_matches_parts"
        ),
        Index("ix_orders_workspace_placed_at", "workspace_id", "placed_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    number: Mapped[str] = mapped_column(String(32))  # what the shopper sees, like SN-48213
    status: Mapped[OrderStatus] = mapped_column(
        str_enum(OrderStatus, name="order_status"), default=OrderStatus.placed
    )
    payment_method: Mapped[PaymentMethod] = mapped_column(
        str_enum(PaymentMethod, name="payment_method", length=16)
    )
    payment_status: Mapped[PaymentStatus] = mapped_column(
        str_enum(PaymentStatus, name="payment_status", length=16), default=PaymentStatus.pending
    )
    subtotal_minor: Mapped[int] = mapped_column(Integer)
    shipping_minor: Mapped[int] = mapped_column(Integer, default=0)
    total_minor: Mapped[int] = mapped_column(Integer)

    placed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    shipped_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    ship_city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    carrier: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tracking_id: Mapped[str | None] = mapped_column(String(60), nullable=True)

    # lazy="raise" turns a forgotten eager load into an error instead of a hidden query, which
    # async SQLAlchemy cannot run anyway.
    customer: Mapped[Customer] = relationship(lazy="raise")
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order",
        lazy="raise",
        cascade="all, delete-orphan",
        order_by="OrderItem.position",
    )
    refunds: Mapped[list[Refund]] = relationship(lazy="raise", order_by="Refund.created_at")


class OrderItem(IdMixin, Base):
    """One line of an order. Name, price and return rule are copied from the product."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity >= 1", name="quantity_positive"),
        CheckConstraint("unit_price_minor >= 0", name="price_not_negative"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    sku: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(160))
    size: Mapped[str | None] = mapped_column(String(20), nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_minor: Mapped[int] = mapped_column(Integer)
    returnable: Mapped[bool] = mapped_column(Boolean, default=True)
    non_returnable_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)

    order: Mapped[Order] = relationship(back_populates="items", lazy="raise")

    @property
    def line_total_minor(self) -> int:
        return self.quantity * self.unit_price_minor
