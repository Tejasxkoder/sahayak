"""What the API says about refunds and approvals."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from sahayak.models import ActorType, RefundStatus
from sahayak.schemas.store import CustomerRef
from sahayak.services.refunds import RefundRow


class RefundRowOut(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    customer: CustomerRef
    item_name: str
    amount_minor: int
    reason: str
    status: RefundStatus
    requested_by: ActorType
    created_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    decision_note: str | None
    conversation_id: uuid.UUID | None


class DecisionIn(BaseModel):
    """Why. Optional, but a rejection with no reason is hard to explain to the customer."""

    note: str | None = Field(default=None, max_length=300)

    @field_validator("note")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


def refund_out(row: RefundRow) -> RefundRowOut:
    refund = row.refund
    return RefundRowOut(
        id=refund.id,
        order_id=refund.order_id,
        order_number=row.order_number,
        customer=CustomerRef(id=row.customer.id, name=row.customer.name),
        item_name=row.item_name,
        amount_minor=refund.amount_minor,
        reason=refund.reason,
        status=refund.status,
        requested_by=refund.requested_by,
        created_at=refund.created_at,
        decided_at=refund.decided_at,
        decided_by=refund.decided_by,
        decision_note=refund.decision_note,
        conversation_id=refund.conversation_id,
    )
