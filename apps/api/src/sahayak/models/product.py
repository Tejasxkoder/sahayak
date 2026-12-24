from __future__ import annotations

import uuid

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin


class Product(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("workspace_id", "sku", name="uq_products_workspace_sku"),
        CheckConstraint("price_minor >= 0", name="price_not_negative"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(60))
    price_minor: Mapped[int] = mapped_column(Integer)
    # Copied onto each order line when the order is placed, so changing this later does not
    # change the rules for orders that were already bought.
    returnable: Mapped[bool] = mapped_column(Boolean, default=True)
    non_returnable_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
