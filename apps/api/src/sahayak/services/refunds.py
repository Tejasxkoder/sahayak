"""Refunds: asking for one, the limit, and a person's decision.

The rules that protect the store's money live here, in code, where nothing a customer or a model
says can change them:

* The return policy decides whether a line may be refunded and for how much. This module never
  second-guesses it and the caller cannot override it.
* A refund inside the workspace's auto-approve limit is issued at once. Above the limit it waits
  for a person. The limit is checked against everything already refunded on the order, so asking
  for the lines one at a time does not get around it.
* There is at most one refund that still counts per order line, enforced by the database. Asking
  again for the same thing returns the refund that exists instead of making a second one.
* A decision is final. Deciding again the same way changes nothing, and deciding the other way
  is a conflict.

Nothing here commits. The caller does, so a refund, its audit record and the message to the
customer are saved together or not at all.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import Conflict, NotFound, Unprocessable
from sahayak.core.language import detect_language
from sahayak.core.money import format_money
from sahayak.models import (
    Conversation,
    Customer,
    MessageRole,
    Order,
    OrderItem,
    Refund,
    RefundStatus,
    Workspace,
)
from sahayak.services import audit
from sahayak.services import conversations as conversation_service
from sahayak.services import orders as order_service
from sahayak.services import webhooks as webhook_service
from sahayak.services.audit import Actor

# Refund lines one conversation may ask for. A confused or manipulated model cannot ask for
# refunds without end.
MAX_LINES_PER_CONVERSATION = 5
AUTO_APPROVED = "Auto-approved (within the limit)"

DECISION_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "approved": "Good news: your refund of {amount} for {item} (order {number}) has been "
        "approved.",
        "rejected": "An update on your refund for {item} (order {number}): our team could not "
        "approve it.{note}",
        "note": " Reason: {note}",
    },
    "hinglish": {
        "approved": "Good news: order {number} ke {item} ka {amount} ka refund approve ho gaya "
        "hai.",
        "rejected": "Order {number} ke {item} ke refund ka update: hamari team ise approve nahi "
        "kar saki.{note}",
        "note": " Wajah: {note}",
    },
    "hi": {
        "approved": "अच्छी खबर: ऑर्डर {number} के {item} का {amount} का रिफंड मंज़ूर हो गया है।",
        "rejected": "ऑर्डर {number} के {item} के रिफंड की जानकारी: हमारी टीम इसे मंज़ूर नहीं कर सकी।{note}",
        "note": " कारण: {note}",
    },
}


@dataclass(frozen=True, slots=True)
class RefundRequest:
    refunds: list[Refund]
    total_minor: int
    needs_approval: bool  # at least one of them is waiting for a person
    replayed: bool  # these refunds already existed for this conversation


@dataclass(frozen=True, slots=True)
class RefundRow:
    """A refund with the names a list needs, so the API does not do a query per row."""

    refund: Refund
    order_number: str
    item_name: str
    customer: Customer


def _names(order: Order) -> dict[uuid.UUID, str]:
    return {item.id: item.name for item in order.items}


async def request_refund(
    session: AsyncSession,
    workspace: Workspace,
    order: Order,
    item_ids: list[uuid.UUID],
    reason: str,
    *,
    actor: Actor,
    conversation_id: uuid.UUID | None,
    now: datetime,
) -> RefundRequest:
    """Refund these lines of the order in full, now or after a person approves.

    ``order`` is loaded with its items and refunds. Raises ``Unprocessable`` with a code the
    caller can act on: ``refund_no_items``, ``refund_not_allowed`` (the policy says no, the reasons
    are in ``details``) or ``refund_limit_reached``, and ``Conflict`` when someone else just asked
    for one of these lines.
    """
    wanted = list(dict.fromkeys(item_ids))
    if not wanted:
        raise Unprocessable("Choose at least one line to refund", code="refund_no_items")

    live = {r.order_item_id: r for r in order.refunds if r.status is not RefundStatus.rejected}
    already = [live[item_id] for item_id in wanted if item_id in live]
    if (
        already
        and len(already) == len(wanted)
        and conversation_id is not None
        and all(r.conversation_id == conversation_id for r in already)
    ):
        # The same request again, from the same conversation: hand back what is there.
        return RefundRequest(
            refunds=already,
            total_minor=sum(r.amount_minor for r in already),
            needs_approval=any(r.status is RefundStatus.pending_approval for r in already),
            replayed=True,
        )

    if conversation_id is not None:
        asked = await session.scalar(
            select(func.count())
            .select_from(Refund)
            .where(Refund.conversation_id == conversation_id)
        )
        if (asked or 0) + len(wanted) > MAX_LINES_PER_CONVERSATION:
            raise Unprocessable(
                "Too many refunds were requested in this conversation. "
                "A teammate has to take over.",
                code="refund_limit_reached",
            )

    _, decision = await order_service.check_return(session, workspace, order.id, wanted, now=now)
    if not decision.eligible or any(not line.eligible for line in decision.lines):
        reasons = [f.message for f in decision.findings] or ["this cannot be refunded"]
        raise Unprocessable(
            "The return policy does not allow this refund",
            code="refund_not_allowed",
            details=reasons,
        )

    # Everything already refunded on the order counts toward the limit, not only this request.
    so_far = order_service.counted_refunds(order)
    needs_approval = (
        decision.approval_required
        or so_far + decision.refundable_minor > workspace.auto_approve_limit_minor
    )
    refunds = [
        Refund(
            workspace_id=workspace.id,
            order_id=order.id,
            order_item_id=line.item_id,
            amount_minor=line.refundable_minor,
            reason=reason.strip()[:200] or "customer request",
            status=RefundStatus.pending_approval if needs_approval else RefundStatus.processed,
            requested_by=actor.type,
            conversation_id=conversation_id,
            decided_at=None if needs_approval else now,
            decided_by=None if needs_approval else AUTO_APPROVED,
        )
        for line in decision.lines
    ]
    try:
        async with session.begin_nested():
            session.add_all(refunds)
            await session.flush()
    except IntegrityError as exc:
        # Another request got to one of these lines between our check and our insert.
        raise Conflict(
            "A refund for one of these items was just requested",
            code="refund_already_requested",
        ) from exc

    names = _names(order)
    for refund in refunds:
        order.refunds.append(refund)
        amount = format_money(refund.amount_minor, workspace.currency)
        item = names.get(refund.order_item_id, "item")
        audit.record(
            session,
            workspace.id,
            actor,
            "refund.requested" if needs_approval else "refund.auto_approved",
            f"{actor.label} {'asked for' if needs_approval else 'issued'} a refund of {amount} "
            f"for {item} on order {order.number}"
            + (" (waiting for approval)" if needs_approval else ""),
            target_type="refund",
            target_id=refund.id,
            details={
                "order_number": order.number,
                "item": item,
                "amount_minor": refund.amount_minor,
                "reason": refund.reason,
                "limit_minor": workspace.auto_approve_limit_minor,
                "already_refunded_minor": so_far,
                "conversation_id": str(conversation_id) if conversation_id else None,
            },
        )
        await webhook_service.enqueue(
            session,
            workspace.id,
            "refund.requested" if needs_approval else "refund.approved",
            webhook_service.refund_event_data(
                refund,
                order_number=order.number,
                item=item,
                currency=workspace.currency,
                auto_approved=not needs_approval,
            ),
            now,
        )
    return RefundRequest(
        refunds=refunds,
        total_minor=decision.refundable_minor,
        needs_approval=needs_approval,
        replayed=False,
    )


# ---- reading ------------------------------------------------------------------------------


def _row_query(workspace_id: uuid.UUID):  # noqa: ANN202
    return (
        select(Refund, Order.number, OrderItem.name, Customer)
        .join(Order, Order.id == Refund.order_id)
        .join(OrderItem, OrderItem.id == Refund.order_item_id)
        .join(Customer, Customer.id == Order.customer_id)
        .where(Refund.workspace_id == workspace_id)
    )


async def list_refunds(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    status: RefundStatus | None,
    order_id: uuid.UUID | None,
    limit: int,
    offset: int,
) -> tuple[list[RefundRow], int]:
    filters = []
    if status:
        filters.append(Refund.status == status)
    if order_id:
        filters.append(Refund.order_id == order_id)
    total = await session.scalar(
        select(func.count())
        .select_from(Refund)
        .where(Refund.workspace_id == workspace_id, *filters)
    )
    rows = await session.execute(
        _row_query(workspace_id)
        .where(*filters)
        .order_by(Refund.created_at.desc(), Refund.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [RefundRow(*row) for row in rows.all()], total or 0


async def get_refund_row(
    session: AsyncSession, workspace_id: uuid.UUID, refund_id: uuid.UUID
) -> RefundRow:
    row = (await session.execute(_row_query(workspace_id).where(Refund.id == refund_id))).first()
    if row is None:
        raise NotFound("Refund not found", code="refund_not_found")
    return RefundRow(*row)


# ---- a person decides ---------------------------------------------------------------------


async def decide(
    session: AsyncSession,
    workspace: Workspace,
    refund_id: uuid.UUID,
    *,
    approve: bool,
    note: str | None,
    actor: Actor,
    now: datetime,
) -> bool:
    """Approve or reject a refund that is waiting. Returns whether anything changed.

    Deciding the same way twice is fine and changes nothing, so a double click or a retry is
    safe. Deciding the other way is a conflict: the first decision stands.
    """
    refund = await session.scalar(
        select(Refund)
        .where(Refund.workspace_id == workspace.id, Refund.id == refund_id)
        .with_for_update()
    )
    if refund is None:
        raise NotFound("Refund not found", code="refund_not_found")

    if refund.status is not RefundStatus.pending_approval:
        same = (
            refund.status in (RefundStatus.processed, RefundStatus.approved)
            if approve
            else refund.status is RefundStatus.rejected
        )
        if same:
            return False
        raise Conflict(
            f"This refund was already {refund.status.value.replace('_', ' ')}",
            code="refund_already_decided",
        )

    refund.status = RefundStatus.processed if approve else RefundStatus.rejected
    refund.decided_at = now
    refund.decided_by = actor.label[:160]
    refund.decision_note = (note or "").strip()[:300] or None

    row = await get_refund_row(session, workspace.id, refund.id)
    amount = format_money(refund.amount_minor, workspace.currency)
    audit.record(
        session,
        workspace.id,
        actor,
        "refund.approved" if approve else "refund.rejected",
        f"{actor.label} {'approved' if approve else 'rejected'} the refund of {amount} for "
        f"{row.item_name} on order {row.order_number}",
        target_type="refund",
        target_id=refund.id,
        details={
            "order_number": row.order_number,
            "amount_minor": refund.amount_minor,
            "note": refund.decision_note,
        },
    )
    await webhook_service.enqueue(
        session,
        workspace.id,
        "refund.approved" if approve else "refund.rejected",
        webhook_service.refund_event_data(
            refund, order_number=row.order_number, item=row.item_name, currency=workspace.currency
        ),
        now,
    )
    if refund.conversation_id is not None:
        await _tell_the_customer(session, workspace, refund, row, amount, approve, now)
    return True


async def _tell_the_customer(
    session: AsyncSession,
    workspace: Workspace,
    refund: Refund,
    row: RefundRow,
    amount: str,
    approve: bool,
    now: datetime,
) -> None:
    """Say it in the conversation where they asked, in the language they were using."""
    assert refund.conversation_id is not None
    conversation = await conversation_service.get_conversation(
        session, workspace.id, refund.conversation_id, for_update=True
    )
    messages = await conversation_service.list_messages(session, conversation.id)
    said = [m.content or "" for m in messages if m.role is MessageRole.user]
    language = _language_of(conversation, said)
    text = DECISION_TEXT[language]
    note = text["note"].format(note=refund.decision_note) if refund.decision_note else ""
    key = "approved" if approve else "rejected"
    await conversation_service.append_notice(
        session,
        conversation,
        text[key].format(amount=amount, item=row.item_name, number=row.order_number, note=note),
        now=now,
    )


def _language_of(conversation: Conversation, customer_messages: list[str]) -> str:
    if conversation.language is not None:
        return conversation.language.value
    # The last message may be a bare "yes", so look back a little for one that shows the language.
    for text in reversed(customer_messages[-3:]):
        language = detect_language(text)
        if language != "en":
            return language
    return "en"
