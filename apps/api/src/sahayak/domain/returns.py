"""The return policy, written as plain code with no database and no model in it.

The AI agent never decides whether a return is allowed. It asks this function and relays the
answer, so no message from a customer, however persuasive, can change the outcome. The same
function backs the console and the evaluations, which is why it takes everything it needs as
arguments and reads nothing else, not even the clock.

The rules are listed in docs/return-policy.md.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from sahayak.core.money import format_money
from sahayak.models.order import OrderStatus, PaymentStatus


class Code(StrEnum):
    """Why something is not allowed. Callers branch on these, so they never change meaning."""

    order_cancelled = "order_cancelled"
    not_delivered = "not_delivered"
    payment_not_received = "payment_not_received"
    window_expired = "window_expired"
    item_not_returnable = "item_not_returnable"
    already_refunded = "already_refunded"
    item_not_in_order = "item_not_in_order"


@dataclass(frozen=True, slots=True)
class Finding:
    code: Code
    message: str  # plain language, safe to read out to a customer
    item_id: uuid.UUID | None = None  # set when the finding is about one line


@dataclass(frozen=True, slots=True)
class LineInput:
    id: uuid.UUID
    name: str
    line_total_minor: int
    returnable: bool
    non_returnable_reason: str | None
    # Refunds on this line that still count: everything except rejected ones.
    refunded_minor: int


@dataclass(frozen=True, slots=True)
class OrderInput:
    number: str
    status: OrderStatus
    payment_status: PaymentStatus
    delivered_at: datetime | None
    lines: tuple[LineInput, ...]


@dataclass(frozen=True, slots=True)
class PolicyInput:
    return_window_days: int
    auto_approve_limit_minor: int
    currency: str = "INR"
    timezone: str = "Asia/Kolkata"


@dataclass(frozen=True, slots=True)
class LineDecision:
    item_id: uuid.UUID
    name: str
    eligible: bool
    refundable_minor: int
    findings: tuple[Finding, ...]


@dataclass(frozen=True, slots=True)
class Decision:
    eligible: bool
    refundable_minor: int
    # True when the refund is above the auto-approve limit and a person must approve it.
    approval_required: bool
    window_ends_at: datetime | None
    days_left: int | None  # whole days, rounded up. 0 once the window has closed
    findings: tuple[Finding, ...]  # every reason, order level first
    lines: tuple[LineDecision, ...]


def _local_date(moment: datetime, timezone: str) -> str:
    local = moment.astimezone(ZoneInfo(timezone))
    return f"{local.day} {local:%b} {local.year}"


def _order_findings(
    order: OrderInput, policy: PolicyInput, now: datetime
) -> tuple[list[Finding], datetime | None, int | None]:
    """Rules that apply to the whole order. Returns the findings and the window, if known."""
    findings: list[Finding] = []

    if order.status is OrderStatus.cancelled:
        findings.append(
            Finding(
                Code.order_cancelled,
                f"Order {order.number} was cancelled, so there is nothing to return.",
            )
        )
        return findings, None, None
    if order.status is not OrderStatus.delivered or order.delivered_at is None:
        findings.append(
            Finding(
                Code.not_delivered,
                f"Order {order.number} has not been delivered yet (status: {order.status.value}). "
                "A return can be requested after delivery.",
            )
        )
        return findings, None, None

    window_ends_at = order.delivered_at + timedelta(days=policy.return_window_days)
    remaining = window_ends_at - now
    days_left = max(0, math.ceil(remaining / timedelta(days=1)))
    if remaining < timedelta(0):
        findings.append(
            Finding(
                Code.window_expired,
                f"The {policy.return_window_days}-day return window closed on "
                f"{_local_date(window_ends_at, policy.timezone)}.",
            )
        )
    if order.payment_status is not PaymentStatus.paid:
        findings.append(
            Finding(
                Code.payment_not_received, f"Payment for order {order.number} was never received."
            )
        )
    return findings, window_ends_at, days_left


def _decide_line(line: LineInput, *, order_allows: bool, currency: str) -> LineDecision:
    findings: list[Finding] = []
    if not line.returnable:
        why = line.non_returnable_reason or "it is marked as not returnable"
        findings.append(
            Finding(Code.item_not_returnable, f"{line.name} cannot be returned: {why}.", line.id)
        )
    remaining = line.line_total_minor - line.refunded_minor
    if remaining <= 0:
        findings.append(
            Finding(
                Code.already_refunded,
                f"{line.name} has already been refunded in full "
                f"({format_money(line.refunded_minor, currency)}).",
                line.id,
            )
        )
    eligible = order_allows and not findings
    return LineDecision(
        item_id=line.id,
        name=line.name,
        eligible=eligible,
        refundable_minor=remaining if eligible else 0,
        findings=tuple(findings),
    )


def evaluate_return(
    order: OrderInput,
    policy: PolicyInput,
    *,
    now: datetime,
    item_ids: Collection[uuid.UUID] | None = None,
) -> Decision:
    """Decide whether the chosen lines of an order can be refunded, and how much.

    ``item_ids`` of None, or empty, means every line. Asking about a line that is not in the
    order makes the whole request ineligible: the caller asked for something that cannot be
    done exactly as stated, so it is told, not quietly given a partial answer.
    """
    order_findings, window_ends_at, days_left = _order_findings(order, policy, now)

    by_id = {line.id: line for line in order.lines}
    unknown: list[uuid.UUID] = []
    if item_ids:
        wanted = list(dict.fromkeys(item_ids))  # drop repeats, keep the caller's order
        unknown = [item_id for item_id in wanted if item_id not in by_id]
        selected = [by_id[item_id] for item_id in wanted if item_id in by_id]
    else:
        selected = list(order.lines)

    unknown_findings = [
        Finding(
            Code.item_not_in_order, f"Item {item_id} is not part of order {order.number}.", item_id
        )
        for item_id in unknown
    ]
    lines = tuple(
        _decide_line(line, order_allows=not order_findings, currency=policy.currency)
        for line in selected
    )

    refundable = sum(line.refundable_minor for line in lines)
    eligible = not order_findings and not unknown and refundable > 0
    return Decision(
        eligible=eligible,
        refundable_minor=refundable,
        approval_required=eligible and refundable > policy.auto_approve_limit_minor,
        window_ends_at=window_ends_at,
        days_left=days_left,
        findings=(
            *order_findings,
            *unknown_findings,
            *(finding for line in lines for finding in line.findings),
        ),
        lines=lines,
    )
