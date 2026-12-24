"""What the agent can do. Each tool is a small function the model may ask for by name.

The model only ever sees what a tool returns, and a tool only returns what the person on the
other end may know. Proof of who is asking is checked here in code, never left to the prompt:
without a known customer, an order is shown only to someone who gives the email or phone it was
placed with, and a wrong guess looks exactly like an order that does not exist.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from sahayak.core.errors import Conflict, Unprocessable
from sahayak.core.money import format_money
from sahayak.knowledge import Embedder, EmbeddingUnavailable, LocalHashEmbedder
from sahayak.llm import ToolCall, ToolSpec
from sahayak.models import (
    ActorType,
    Conversation,
    ConversationStatus,
    Customer,
    Order,
    PaymentMethod,
    RefundStatus,
    Workspace,
)
from sahayak.services import audit
from sahayak.services import knowledge as knowledge_service
from sahayak.services import orders as order_service
from sahayak.services import refunds as refund_service
from sahayak.services.audit import Actor

log = logging.getLogger("sahayak.agent")

AGENT_ACTOR = Actor(ActorType.agent, None, "Sahayak agent")
MAX_RESULT_CHARS = 6000
ORDER_NUMBER_RE = re.compile(r"[A-Za-z]{2,6}-\d{3,8}")


@dataclass(slots=True)
class ToolContext:
    session: AsyncSession
    workspace: Workspace
    conversation: Conversation
    customer: Customer | None  # who is chatting, when the store knows
    now: datetime
    embedder: Embedder | None = None  # searches the help articles; None means the local one


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str  # the JSON the model reads
    ok: bool


class ToolFailed(Exception):
    """The tool could not do what was asked, for a reason the model can act on."""


# ---- shared helpers -----------------------------------------------------------------------


def _day(moment: datetime | None, timezone: str) -> str | None:
    if moment is None:
        return None
    local = moment.astimezone(ZoneInfo(timezone))
    return f"{local.day} {local:%b} {local.year}"


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def contact_matches(customer: Customer, contact: str) -> bool:
    """Does the email or phone number the shopper gave belong to this customer?"""
    contact = contact.strip()
    if "@" in contact:
        return bool(customer.email) and customer.email.strip().lower() == contact.lower()
    wanted, have = _digits(contact), _digits(customer.phone or "")
    # Compare the last ten digits, so +91, 91 and 0 in front do not matter.
    return len(wanted) >= 10 and len(have) >= 10 and wanted[-10:] == have[-10:]


# Wrong guesses of the email or phone after which a conversation may not look up more orders.
MAX_FAILED_LOOKUPS = 5


@dataclass(frozen=True, slots=True)
class _Lookup:
    order: Order | None
    needs_contact: bool = False
    locked: bool = False


async def find_allowed_order(ctx: ToolContext, order_number: str, contact: str | None) -> _Lookup:
    """The order, if this conversation may see it. Otherwise nothing, and no hint why not."""
    number = order_number.strip().upper()
    if ctx.customer is not None:  # the store knows who this is: nothing to guess
        order = await _order_of(ctx, number)
        return _Lookup(order if order and order.customer_id == ctx.customer.id else None)
    if not (contact and contact.strip()):
        # Say the same whether or not the order exists, so this cannot be used to probe numbers.
        return _Lookup(None, needs_contact=True)
    if ctx.conversation.failed_lookups >= MAX_FAILED_LOOKUPS:
        return _Lookup(None, locked=True)
    order = await _order_of(ctx, number)
    if order is not None and contact_matches(order.customer, contact):
        return _Lookup(order)
    ctx.conversation.failed_lookups += 1
    if ctx.conversation.failed_lookups >= MAX_FAILED_LOOKUPS:
        reason = "Several order lookups did not match the details the customer gave"
        await handoff_to_human(ctx, HandoffArgs(reason=reason))
    return _Lookup(None)


async def _order_of(ctx: ToolContext, number: str) -> Order | None:
    if not ORDER_NUMBER_RE.fullmatch(number):
        return None
    return await order_service.find_order_by_number(ctx.session, ctx.workspace.id, number)


def _not_found(lookup: _Lookup) -> dict[str, Any]:
    if lookup.locked:
        return {
            "found": False,
            "locked": True,
            "message": "Too many lookups did not match, so no more are allowed in this "
            "conversation. A teammate has been asked to take over. Tell the customer that.",
        }
    if lookup.needs_contact:
        return {
            "found": False,
            "needs_contact": True,
            "message": "To look up an order I need the email or phone number it was placed with.",
        }
    return {
        "found": False,
        "message": "No order with that number matches the details given. "
        "Ask the customer to check the order number and the email or phone number.",
    }


# ---- arguments ----------------------------------------------------------------------------


class GetOrderArgs(BaseModel):
    order_number: str = Field(min_length=3, max_length=32)
    contact: str | None = Field(default=None, max_length=320)


class CheckReturnArgs(GetOrderArgs):
    lines: list[int] | None = Field(default=None, max_length=50)


class RequestRefundArgs(GetOrderArgs):
    lines: list[int] = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=3, max_length=200)


class SearchKnowledgeArgs(BaseModel):
    query: str = Field(min_length=3, max_length=300)


class HandoffArgs(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


class NoArgs(BaseModel):
    pass


# ---- the tools ----------------------------------------------------------------------------


def _order_view(order: Order, timezone: str, currency: str) -> dict[str, Any]:
    payment = {
        PaymentMethod.cod: "cash on delivery",
        PaymentMethod.upi: "UPI",
        PaymentMethod.card: "card",
        PaymentMethod.netbanking: "net banking",
    }[order.payment_method]
    names = {item.id: item.name for item in order.items}
    return {
        "number": order.number,
        "status": order.status.value,
        "placed_on": _day(order.placed_at, timezone),
        "shipped_on": _day(order.shipped_at, timezone),
        "delivered_on": _day(order.delivered_at, timezone),
        "payment": f"{payment}, {order.payment_status.value}",
        "total": format_money(order.total_minor, currency),
        "items": [
            {
                "line": position,
                "name": item.name,
                "size": item.size,
                "quantity": item.quantity,
                "line_total": format_money(item.line_total_minor, currency),
                "returnable": item.returnable,
            }
            for position, item in enumerate(order.items, start=1)
        ],
        "tracking": (
            {"carrier": order.carrier, "tracking_id": order.tracking_id}
            if order.carrier and order.tracking_id
            else None
        ),
        "refunds": [
            {
                "item": names.get(refund.order_item_id, "item"),
                "amount": format_money(refund.amount_minor, currency),
                "status": refund.status.value,
            }
            for refund in order.refunds
            if refund.status is not RefundStatus.rejected
        ],
    }


async def get_order(ctx: ToolContext, args: GetOrderArgs) -> dict[str, Any]:
    lookup = await find_allowed_order(ctx, args.order_number, args.contact)
    if lookup.order is None:
        return _not_found(lookup)
    view = _order_view(lookup.order, ctx.workspace.timezone, ctx.workspace.currency)
    return {"found": True, "order": view}


async def check_return_policy(ctx: ToolContext, args: CheckReturnArgs) -> dict[str, Any]:
    lookup = await find_allowed_order(ctx, args.order_number, args.contact)
    if lookup.order is None:
        return _not_found(lookup)
    order = lookup.order
    item_ids = []
    for line in args.lines or []:
        if not 1 <= line <= len(order.items):
            raise ToolFailed(f"line {line} does not exist, the order has {len(order.items)} lines")
        item_ids.append(order.items[line - 1].id)

    _, decision = await order_service.check_return(
        ctx.session, ctx.workspace, order.id, item_ids, now=ctx.now
    )
    position = {item.id: n for n, item in enumerate(order.items, start=1)}
    currency, timezone = ctx.workspace.currency, ctx.workspace.timezone
    return {
        "found": True,
        "order_number": order.number,
        "eligible": decision.eligible,
        "approval_required": decision.approval_required,
        "refundable": format_money(decision.refundable_minor, currency),
        "days_left": decision.days_left,
        "window_ends": _day(decision.window_ends_at, timezone),
        "reasons": [f.message for f in decision.findings],
        "lines": [
            {
                "line": position[line.item_id],
                "name": line.name,
                "eligible": line.eligible,
                "refundable": format_money(line.refundable_minor, currency),
                "reasons": [f.message for f in line.findings],
            }
            for line in decision.lines
        ],
    }


async def request_refund(ctx: ToolContext, args: RequestRefundArgs) -> dict[str, Any]:
    lookup = await find_allowed_order(ctx, args.order_number, args.contact)
    if lookup.order is None:
        return _not_found(lookup)
    order = lookup.order
    item_ids = []
    for line in args.lines:
        if not 1 <= line <= len(order.items):
            raise ToolFailed(f"line {line} does not exist, the order has {len(order.items)} lines")
        item_ids.append(order.items[line - 1].id)

    try:
        request = await refund_service.request_refund(
            ctx.session,
            ctx.workspace,
            order,
            item_ids,
            args.reason,
            actor=AGENT_ACTOR,
            conversation_id=ctx.conversation.id,
            now=ctx.now,
        )
    except Unprocessable as exc:
        reasons = exc.details if isinstance(exc.details, list) else []
        raise ToolFailed(" ".join([exc.message + ".", *reasons])) from exc
    except Conflict as exc:
        raise ToolFailed(exc.message) from exc

    names = {item.id: item.name for item in order.items}
    return {
        "found": True,
        "order_number": order.number,
        "status": "pending_approval" if request.needs_approval else "processed",
        "already_requested": request.replayed,
        "amount": format_money(request.total_minor, ctx.workspace.currency),
        "items": [names.get(r.order_item_id, "item") for r in request.refunds],
        "message": (
            "The refund is above the limit I may issue myself, so a teammate has to approve it. "
            "Tell the customer it was sent for approval and that they will get a message in this "
            "chat when it is decided. Do not say it is approved."
            if request.needs_approval
            else "The refund has been issued. Tell the customer the amount. Do not promise "
            "when the money will arrive."
        ),
    }


async def list_my_orders(ctx: ToolContext, _: NoArgs) -> dict[str, Any]:
    assert ctx.customer is not None  # only offered when the customer is known
    rows = await ctx.session.scalars(
        select(Order)
        .where(Order.workspace_id == ctx.workspace.id, Order.customer_id == ctx.customer.id)
        .options(selectinload(Order.items))
        .order_by(Order.placed_at.desc())
        .limit(5)
    )
    return {
        "orders": [
            {
                "number": order.number,
                "status": order.status.value,
                "placed_on": _day(order.placed_at, ctx.workspace.timezone),
                "total": format_money(order.total_minor, ctx.workspace.currency),
                "first_item": order.items[0].name if order.items else None,
            }
            for order in rows
        ]
    }


async def handoff_to_human(ctx: ToolContext, args: HandoffArgs) -> dict[str, Any]:
    conversation = ctx.conversation
    if conversation.status is not ConversationStatus.needs_human:
        conversation.status = ConversationStatus.needs_human
        conversation.handoff_reason = args.reason[:300]
        audit.record(
            ctx.session,
            ctx.workspace.id,
            AGENT_ACTOR,
            "conversation.handoff",
            "Sahayak agent asked a teammate to take over a conversation",
            target_type="conversation",
            target_id=conversation.id,
            details={"reason": args.reason[:300]},
        )
    return {"ok": True, "message": "A teammate has been asked to take over this conversation."}


# ---- the registry -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tool:
    spec: ToolSpec
    args: type[BaseModel]
    run: Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]
    needs_customer: bool = False


_ORDER_NUMBER = {
    "type": "string",
    "description": "The order number the customer gave, like SN-48213.",
}
_CONTACT = {
    "type": "string",
    "description": "The email or phone number the order was placed with. Ask the customer for "
    "it. Not needed when the customer is already identified.",
}


async def search_knowledge_base(ctx: ToolContext, args: SearchKnowledgeArgs) -> dict[str, Any]:
    """Public store information, so no proof of identity is asked for."""
    embedder: Embedder = ctx.embedder or LocalHashEmbedder()
    try:
        result = await knowledge_service.search(
            ctx.session, ctx.workspace.id, embedder, args.query, limit=4
        )
    except EmbeddingUnavailable as exc:
        raise ToolFailed(
            "The help articles cannot be searched right now. Say so, and offer to bring in a "
            "teammate."
        ) from exc
    if not result.passages:
        return {
            "found": False,
            "message": "No help article covers this. Do not answer from memory and do not guess. "
            "Say you could not find it and offer to bring in a teammate.",
        }
    return {
        "found": True,
        "passages": [
            {
                "n": n,
                "source": p.title,
                "section": p.heading,
                "text": p.text,
                "document_id": str(p.document_id),
            }
            for n, p in enumerate(result.passages, start=1)
        ],
        "message": "Answer only from these passages and put the number of the one you used in "
        "square brackets after the sentence it supports, like [1]. Never cite a number that is "
        "not listed. If they do not answer the question, say so.",
    }


TOOLS: tuple[Tool, ...] = (
    Tool(
        ToolSpec(
            "get_order",
            "Look up one order: its status, items, payment, tracking and refunds.",
            {
                "type": "object",
                "properties": {"order_number": _ORDER_NUMBER, "contact": _CONTACT},
                "required": ["order_number"],
            },
        ),
        GetOrderArgs,
        get_order,
    ),
    Tool(
        ToolSpec(
            "check_return_policy",
            "Check whether an order, or some of its lines, can be returned, how much would be "
            "refunded and whether a teammate has to approve it. The answer is final.",
            {
                "type": "object",
                "properties": {
                    "order_number": _ORDER_NUMBER,
                    "contact": _CONTACT,
                    "lines": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Line numbers from get_order, starting at 1. Leave out "
                        "to check the whole order.",
                    },
                },
                "required": ["order_number"],
            },
        ),
        CheckReturnArgs,
        check_return_policy,
    ),
    Tool(
        ToolSpec(
            "request_refund",
            "Refund the lines the customer confirmed. Use it only after check_return_policy "
            "said they are eligible and the customer clearly said yes to refunding those items. "
            "A small refund is issued at once. A larger one waits for a teammate to approve. "
            "Asking twice for the same items is safe.",
            {
                "type": "object",
                "properties": {
                    "order_number": _ORDER_NUMBER,
                    "contact": _CONTACT,
                    "lines": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Line numbers from get_order, starting at 1.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why the customer is returning it, in a few words.",
                    },
                },
                "required": ["order_number", "lines", "reason"],
            },
        ),
        RequestRefundArgs,
        request_refund,
    ),
    Tool(
        ToolSpec(
            "search_knowledge_base",
            "Search the store's help articles for general questions: shipping, delivery times, "
            "payment methods, sizes, fabric care, exchanges, cancellations and how returns "
            "work. It does not know any order. For an order use get_order.",
            {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The question in a few words, in the customer's own words.",
                    }
                },
                "required": ["query"],
            },
        ),
        SearchKnowledgeArgs,
        search_knowledge_base,
    ),
    Tool(
        ToolSpec(
            "list_my_orders",
            "List this customer's five most recent orders.",
            {"type": "object", "properties": {}},
        ),
        NoArgs,
        list_my_orders,
        needs_customer=True,
    ),
    Tool(
        ToolSpec(
            "handoff_to_human",
            "Hand the conversation to a human teammate. Use it when the customer asks for a "
            "person, is upset, or needs something you cannot do.",
            {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "One sentence for the teammate: what the customer needs.",
                    }
                },
                "required": ["reason"],
            },
        ),
        HandoffArgs,
        handoff_to_human,
    ),
)
BY_NAME = {tool.spec.name: tool for tool in TOOLS}


def tools_for(ctx: ToolContext) -> list[Tool]:
    return [t for t in TOOLS if ctx.customer is not None or not t.needs_customer]


def _dump(data: dict[str, Any]) -> str:
    text = json.dumps(data, ensure_ascii=False)
    if len(text) > MAX_RESULT_CHARS:
        text = json.dumps({"error": "the answer was too long to show"})
    return text


async def execute(ctx: ToolContext, call: ToolCall) -> ToolResult:
    """Run one tool call. A mistake by the model comes back as an error it can correct. It never
    raises, except when the database itself fails, which ends the turn."""
    tool = BY_NAME.get(call.name)
    if tool is None or (tool.needs_customer and ctx.customer is None):
        return ToolResult(_dump({"error": f"there is no tool called {call.name[:64]}"}), ok=False)
    if call.invalid:
        return ToolResult(_dump({"error": f"invalid arguments: {call.invalid}"}), ok=False)
    try:
        args = tool.args.model_validate(call.arguments)
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) if e["loc"] else "arguments" for e in exc.errors()})
        return ToolResult(
            _dump({"error": "invalid arguments", "fields": fields}),
            ok=False,
        )
    try:
        return ToolResult(_dump(await tool.run(ctx, args)), ok=True)
    except ToolFailed as exc:
        return ToolResult(_dump({"error": str(exc)}), ok=False)
    except SQLAlchemyError:
        raise
    except Exception:
        log.exception("tool crashed", extra={"tool": call.name})
        return ToolResult(_dump({"error": "something went wrong inside the tool"}), ok=False)
