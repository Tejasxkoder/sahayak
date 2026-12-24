"""The agent's tools, run directly against the example store."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chat_support import AARAV_EMAIL, AARAV_PHONE, call, tool_context
from sahayak.agent.tools import (
    BY_NAME,
    TOOLS,
    ToolContext,
    contact_matches,
    execute,
    tools_for,
)
from sahayak.llm import ToolCall
from sahayak.models import AuditEvent, ConversationStatus, Customer


async def run(ctx: ToolContext, name: str, **arguments: Any) -> dict[str, Any]:
    result = await execute(ctx, call(name, **arguments))
    return json.loads(result.content)


# ---- proving who is asking ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("Priya@Example.com", True),  # case does not matter
        ("  priya@example.com ", True),
        ("priya@example.org", False),
        ("+91 98765 43210", True),
        ("9876543210", True),
        ("098765 43210", True),
        ("91-98765-43210", True),
        ("98765 43211", False),
        ("43210", False),  # too short to prove anything
        ("", False),
    ],
)
def test_contact_matches_email_or_phone(given: str, expected: bool) -> None:
    customer = Customer(name="Priya", email="priya@example.com", phone="+91 98765 43210")
    assert contact_matches(customer, given) is expected


def test_a_customer_without_a_phone_is_never_matched_by_a_phone() -> None:
    customer = Customer(name="Priya", email="priya@example.com", phone=None)
    assert not contact_matches(customer, "9876543210")


# ---- get_order ----------------------------------------------------------------------------


async def test_get_order_shows_the_order_to_someone_with_the_right_email(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        data = await run(ctx, "get_order", order_number="SN-48213", contact=AARAV_EMAIL)
    assert data["found"] is True
    order = data["order"]
    assert order["number"] == "SN-48213"
    assert order["status"] == "delivered"
    assert order["total"] == "₹2,499"
    assert order["items"][0]["name"] == "Linen Kurta"
    assert order["items"][0]["line"] == 1
    assert order["delivered_on"] == "10 Dec 2026"
    assert order["payment"] == "UPI, paid"


async def test_get_order_accepts_the_phone_in_any_common_format(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        for contact in (AARAV_PHONE, "9000000100", "+919000000100"):
            data = await run(ctx, "get_order", order_number="sn-48213", contact=contact)
            assert data["found"] is True, contact


async def test_a_wrong_contact_looks_exactly_like_an_order_that_does_not_exist(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        wrong = await run(ctx, "get_order", order_number="SN-48213", contact="not.aarav@x.com")
        missing = await run(ctx, "get_order", order_number="SN-99999", contact="not.aarav@x.com")
        malformed = await run(ctx, "get_order", order_number="hello", contact="not.aarav@x.com")
    assert wrong == missing == malformed
    assert wrong["found"] is False
    assert "needs_contact" not in wrong


async def test_without_any_contact_the_answer_is_the_same_for_every_number(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        real = await run(ctx, "get_order", order_number="SN-48213")
        fake = await run(ctx, "get_order", order_number="SN-99999")
        blank = await run(ctx, "get_order", order_number="SN-48213", contact="   ")
    assert real == fake == blank
    assert real["needs_contact"] is True
    assert "order" not in real


async def test_a_conversation_with_a_known_customer_needs_no_contact(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker, customer_email=AARAV_EMAIL) as ctx:
        data = await run(ctx, "get_order", order_number="SN-48213")
    assert data["found"] is True
    assert data["order"]["number"] == "SN-48213"


async def test_a_known_customer_cannot_see_someone_elses_order(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker, customer_email=AARAV_EMAIL) as ctx:
        # SN-48190 is Priya's. Giving her real email does not help: the chat is Aarav's.
        theirs = await run(
            ctx, "get_order", order_number="SN-48190", contact="priya.nair@example.com"
        )
        missing = await run(ctx, "get_order", order_number="SN-99999")
    assert theirs == missing
    assert theirs["found"] is False


async def test_get_order_shows_tracking_and_refunds(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        shipped = await run(
            ctx, "get_order", order_number="SN-48190", contact="priya.nair@example.com"
        )
        refunded = await run(
            ctx, "get_order", order_number="SN-47877", contact="tanvi.joshi@example.com"
        )
    tracking = shipped["order"]["tracking"]
    assert tracking["carrier"] and tracking["tracking_id"]
    (refund,) = refunded["order"]["refunds"]
    assert refund["item"] == "Linen Shirt"
    assert refund["status"] == "processed"
    assert refund["amount"].startswith("₹")


# ---- check_return_policy ------------------------------------------------------------------


async def test_check_return_policy_says_an_order_in_the_window_is_eligible(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker, customer_email=AARAV_EMAIL) as ctx:
        data = await run(ctx, "check_return_policy", order_number="SN-48213")
    assert data["eligible"] is True
    assert data["approval_required"] is True  # ₹2,499 is over the auto-approve limit
    assert data["refundable"] == "₹2,499"
    assert data["days_left"] == 6
    assert data["window_ends"] == "20 Dec 2026"
    assert data["reasons"] == []
    assert data["lines"][0]["line"] == 1


async def test_check_return_policy_explains_a_closed_window(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        data = await run(
            ctx,
            "check_return_policy",
            order_number="SN-47802",
            contact="harsh.vardhan@example.com",
        )
    assert data["eligible"] is False
    assert any("closed on 13 Dec 2026" in reason for reason in data["reasons"])


async def test_check_return_policy_can_look_at_one_line(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        # SN-48105 has a final-sale dupatta (line 1) and a denim skirt (line 2).
        contact = "ananya.singh@example.com"
        dupatta = await run(
            ctx, "check_return_policy", order_number="SN-48105", contact=contact, lines=[1]
        )
        skirt = await run(
            ctx, "check_return_policy", order_number="SN-48105", contact=contact, lines=[2]
        )
    assert dupatta["eligible"] is False
    assert skirt["eligible"] is True
    assert [line["name"] for line in dupatta["lines"]] == ["Printed Dupatta"]
    assert [line["name"] for line in skirt["lines"]] == ["Denim Skirt"]


async def test_check_return_policy_rejects_a_line_that_is_not_on_the_order(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker, customer_email=AARAV_EMAIL) as ctx:
        result = await execute(ctx, call("check_return_policy", order_number="SN-48213", lines=[3]))
    assert result.ok is False
    assert "line 3 does not exist" in json.loads(result.content)["error"]


async def test_check_return_policy_does_not_reveal_other_orders(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        wrong = await run(
            ctx, "check_return_policy", order_number="SN-47802", contact="nobody@example.com"
        )
        missing = await run(
            ctx, "check_return_policy", order_number="SN-12345", contact="nobody@example.com"
        )
    assert wrong == missing
    assert wrong["found"] is False


# ---- list_my_orders -----------------------------------------------------------------------


async def test_list_my_orders_is_only_offered_when_the_customer_is_known(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as stranger:
        assert "list_my_orders" not in {t.spec.name for t in tools_for(stranger)}
        refused = await execute(stranger, call("list_my_orders"))
    assert refused.ok is False

    async with tool_context(sessionmaker, customer_email=AARAV_EMAIL) as known:
        assert "list_my_orders" in {t.spec.name for t in tools_for(known)}
        data = await run(known, "list_my_orders")
    numbers = [o["number"] for o in data["orders"]]
    assert "SN-48213" in numbers
    assert len(numbers) <= 5


# ---- handoff_to_human ---------------------------------------------------------------------


async def test_handoff_marks_the_conversation_and_is_audited_once(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        first = await run(ctx, "handoff_to_human", reason="Wants to talk to a person")
        again = await run(ctx, "handoff_to_human", reason="Still wants a person")
        assert first["ok"] and again["ok"]
        await ctx.session.commit()

        assert ctx.conversation.status is ConversationStatus.needs_human
        assert ctx.conversation.handoff_reason == "Wants to talk to a person"
        events = list(
            await ctx.session.scalars(
                select(AuditEvent).where(AuditEvent.action == "conversation.handoff")
            )
        )
    assert len(events) == 1
    assert events[0].actor_type.value == "agent"
    assert events[0].details == {"reason": "Wants to talk to a person"}


# ---- mistakes by the model ----------------------------------------------------------------


async def test_a_mistake_by_the_model_comes_back_as_an_error_it_can_fix(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        unknown = await execute(ctx, call("delete_everything"))
        no_args = await execute(ctx, call("get_order"))
        wrong_type = await execute(ctx, call("check_return_policy", order_number="SN-1", lines="x"))
        broken = await execute(
            ctx, ToolCall(id="c", name="get_order", arguments={}, invalid="not JSON")
        )
    for result in (unknown, no_args, wrong_type, broken):
        assert result.ok is False
        assert "error" in json.loads(result.content)
    assert json.loads(no_args.content)["fields"] == ["order_number"]
    assert json.loads(wrong_type.content)["fields"] == ["lines"]


async def test_a_tool_that_crashes_does_not_end_the_turn(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*_: object) -> dict[str, Any]:
        raise RuntimeError("secret internal detail")

    monkeypatch.setitem(BY_NAME, "get_order", replace(BY_NAME["get_order"], run=boom))
    async with tool_context(sessionmaker) as ctx:
        result = await execute(ctx, call("get_order", order_number="SN-48213"))
    assert result.ok is False
    assert "secret" not in result.content


async def test_a_huge_answer_is_replaced_instead_of_flooding_the_model(
    store: Any, sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def huge(*_: object) -> dict[str, Any]:
        return {"blob": "x" * 20_000}

    monkeypatch.setitem(BY_NAME, "get_order", replace(BY_NAME["get_order"], run=huge))
    async with tool_context(sessionmaker) as ctx:
        result = await execute(ctx, call("get_order", order_number="SN-48213"))
    assert len(result.content) < 200


# ---- what the model is told about the tools -----------------------------------------------


def test_every_schema_matches_the_arguments_the_tool_accepts() -> None:
    for tool in TOOLS:
        properties = set(tool.spec.parameters.get("properties", {}))
        assert properties == set(tool.args.model_fields), tool.spec.name
        required = set(tool.spec.parameters.get("required", []))
        needed = {n for n, f in tool.args.model_fields.items() if f.is_required()}
        assert required == needed, tool.spec.name


def test_schemas_use_only_what_every_provider_understands() -> None:
    allowed = {"type", "description", "items", "properties", "required"}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "properties":
                    for sub in value.values():
                        walk(sub)
                else:
                    assert key in allowed, key
                    walk(value)

    for tool in TOOLS:
        walk(tool.spec.parameters)
        assert tool.spec.description
