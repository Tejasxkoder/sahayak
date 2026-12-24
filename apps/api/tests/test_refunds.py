"""Refunds and human approval: the limit, asking twice, and a person's decision."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chat_support import call, detail, reply_of, say, start, tool_context, tool_results, tools_used
from llm_fakes import Scripted, tool_call_step
from sahayak.agent.tools import ToolContext, execute
from sahayak.core.errors import Conflict
from sahayak.llm import FallbackLLM
from sahayak.models import ActorType, AuditEvent, Refund, RefundStatus, Workspace
from sahayak.services import orders as order_service
from sahayak.services import refunds as refund_service
from sahayak.services.audit import Actor
from support import API, NOW, bearer, register

Store = dict[str, dict[str, Any]]

AARAV = "aarav.mehta@example.com"  # SN-48213: Linen Kurta, ₹2,499, above the ₹2,000 limit
ANANYA = "ananya.singh@example.com"  # SN-48105: line 1 is final sale, line 2 is ₹1,599
TANVI = "tanvi.joshi@example.com"  # SN-47877: Linen Shirt already refunded, Chino ₹1,799 left


async def run(ctx: ToolContext, name: str, **arguments: Any) -> dict[str, Any]:
    return json.loads((await execute(ctx, call(name, **arguments))).content)


async def refunds_for(
    client: httpx.AsyncClient,
    caller: dict[str, Any],
    order_number: str | None = None,
    **params: Any,
) -> list[dict[str, Any]]:
    response = await client.get(
        f"{API}/refunds", headers=bearer(caller), params={"limit": 100, **params}
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    return [r for r in items if order_number is None or r["order_number"] == order_number]


async def the_refund_for(client: httpx.AsyncClient, caller: dict[str, Any], number: str) -> dict:
    (refund,) = await refunds_for(client, caller, number)
    return refund


async def decide(
    client: httpx.AsyncClient, caller: dict[str, Any], refund_id: str, verb: str, **body: str
) -> httpx.Response:
    return await client.post(
        f"{API}/refunds/{refund_id}/{verb}", headers=bearer(caller), json=body or None
    )


async def audit_actions(client: httpx.AsyncClient, caller: dict[str, Any], action: str) -> list:
    response = await client.get(
        f"{API}/audit", headers=bearer(caller), params={"action": action, "limit": 100}
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def ask_for_refund(
    client: httpx.AsyncClient,
    caller: dict[str, Any],
    order: str,
    email: str,
    *,
    hinglish: bool = False,
) -> tuple[str, dict[str, Any]]:
    """The customer asks, hears the order is eligible, and says yes. Returns the conversation id
    and the turn in which the refund was requested."""
    conversation = await start(client, caller)
    ask = f"mera order {order} wapas karna hai, email {email}" if hinglish else (
        f"I want to return order {order}, my email is {email}"
    )  # fmt: skip
    await say(client, caller, conversation["id"], ask)
    turn = await say(client, caller, conversation["id"], "haan" if hinglish else "yes please")
    return conversation["id"], turn


# ---- inside the limit: issued at once -----------------------------------------------------


async def test_a_refund_inside_the_limit_is_issued_without_a_person(
    client: httpx.AsyncClient, store: Store
) -> None:
    _, turn = await ask_for_refund(client, store["agent"], "SN-48105", ANANYA)
    assert tools_used(turn) == ["request_refund"]
    result = tool_results(turn)[0]
    assert result["status"] == "processed"
    assert result["items"] == ["Denim Skirt"]  # the final-sale dupatta is left out
    assert "has been issued" in reply_of(turn)
    assert "₹1,599" in reply_of(turn)

    refund = await the_refund_for(client, store["viewer"], "SN-48105")
    assert refund["status"] == "processed"
    assert refund["decided_by"] == "Auto-approved (within the limit)"
    assert refund["requested_by"] == "agent"
    assert refund["amount_minor"] == 159_900
    assert len(await audit_actions(client, store["admin"], "refund.auto_approved")) == 1


# ---- above the limit: waits for a person --------------------------------------------------


async def test_a_refund_above_the_limit_waits_for_a_person_and_the_agent_says_so(
    client: httpx.AsyncClient, store: Store
) -> None:
    _, turn = await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    assert tool_results(turn)[0]["status"] == "pending_approval"
    assert "teammate for approval" in reply_of(turn)
    assert "approved" not in reply_of(turn)

    waiting = await the_refund_for(client, store["viewer"], "SN-48213")
    assert waiting["status"] == "pending_approval"
    assert waiting["amount_minor"] == 249_900
    assert waiting["decided_at"] is None
    assert waiting["customer"]["name"] == "Aarav Mehta"
    assert waiting["item_name"] == "Linen Kurta"
    assert len(await audit_actions(client, store["admin"], "refund.requested")) == 1


async def test_the_limit_counts_everything_already_refunded_on_the_order(
    store: Store, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    # The chinos are ₹1,799, under the ₹2,000 limit. But ₹1,899 already went back on this order.
    async with tool_context(sessionmaker) as ctx:
        result = await run(
            ctx, "request_refund", order_number="SN-47877", contact=TANVI, lines=[2], reason="size"
        )
    assert result["status"] == "pending_approval"


# ---- a person decides ---------------------------------------------------------------------


async def test_a_person_approves_and_the_customer_hears_it_in_the_chat(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation_id, _ = await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")

    approved = await decide(client, store["agent"], waiting["id"], "approve")
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "processed"
    assert body["decided_by"] == "Team Member"
    assert body["decided_at"] is not None

    messages = (await detail(client, store["viewer"], conversation_id))["messages"]
    last = messages[-1]
    assert last["role"] == "assistant"
    assert last["provider"] == "Sahayak agent"
    assert last["tool_calls"] == []
    assert "₹2,499" in last["content"] and "Linen Kurta" in last["content"]
    assert "approve ho gaya" not in last["content"]  # this customer wrote in English
    assert [m["position"] for m in messages] == list(range(len(messages)))

    (event,) = await audit_actions(client, store["admin"], "refund.approved")
    assert event["target_id"] == waiting["id"]


async def test_a_rejection_tells_a_hinglish_customer_why_in_hinglish_and_frees_the_line(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation_id, _ = await ask_for_refund(
        client, store["agent"], "SN-48213", AARAV, hinglish=True
    )
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")
    rejected = await decide(
        client, store["agent"], waiting["id"], "reject", note="  item looks used  "
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["decision_note"] == "item looks used"

    last = (await detail(client, store["viewer"], conversation_id))["messages"][-1]["content"]
    assert "approve nahi kar saki" in last
    assert "Wajah: item looks used" in last

    # A rejected refund counts for nothing, so the customer can ask again.
    order = await client.get(f"{API}/orders/{waiting['order_id']}", headers=bearer(store["viewer"]))
    assert order.json()["refunded_minor"] == 0
    _, again = await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    assert tool_results(again)[0]["status"] == "pending_approval"


async def test_deciding_the_same_way_twice_changes_nothing_and_the_other_way_is_a_conflict(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation_id, _ = await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")

    first = await decide(client, store["agent"], waiting["id"], "approve")
    again = await decide(client, store["admin"], waiting["id"], "approve")
    assert first.status_code == again.status_code == 200
    assert again.json()["decided_at"] == first.json()["decided_at"]  # the first one stands

    flipped = await decide(client, store["admin"], waiting["id"], "reject", note="changed my mind")
    assert flipped.status_code == 409
    assert flipped.json()["error"]["code"] == "refund_already_decided"
    assert (await the_refund_for(client, store["viewer"], "SN-48213"))["status"] == "processed"

    # One message to the customer and one audit record, not two.
    messages = (await detail(client, store["viewer"], conversation_id))["messages"]
    assert sum(m["provider"] == "Sahayak agent" for m in messages) == 1
    assert len(await audit_actions(client, store["admin"], "refund.approved")) == 1
    assert await audit_actions(client, store["admin"], "refund.rejected") == []


async def test_a_decision_needs_staff_and_stays_inside_the_workspace(
    client: httpx.AsyncClient, store: Store
) -> None:
    await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")

    viewer = await decide(client, store["viewer"], waiting["id"], "approve")
    assert viewer.status_code == 403
    assert viewer.json()["error"]["code"] == "insufficient_role"
    assert (await client.post(f"{API}/refunds/{waiting['id']}/approve")).status_code == 401

    other = await register(
        client, email="owner@other.in", workspace_name="Other", full_name="Other Owner"
    )
    refused = await decide(client, other, waiting["id"], "approve")
    assert refused.status_code == 404
    assert refused.json()["error"]["code"] == "refund_not_found"
    seen = await client.get(f"{API}/refunds/{waiting['id']}", headers=bearer(other))
    assert seen.status_code == 404
    assert await refunds_for(client, other) == []
    assert (await the_refund_for(client, store["viewer"], "SN-48213"))[
        "status"
    ] == "pending_approval"


async def test_a_decision_needs_no_body_but_the_note_has_a_limit(
    client: httpx.AsyncClient, store: Store
) -> None:
    await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")
    too_long = await decide(client, store["agent"], waiting["id"], "reject", note="x" * 301)
    assert too_long.status_code == 422
    assert (await decide(client, store["agent"], waiting["id"], "reject")).status_code == 200


# ---- asking twice -------------------------------------------------------------------------


async def test_asking_again_for_the_same_items_returns_the_same_refund(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    ask = tool_call_step(
        "request_refund", order_number="SN-48213", contact=AARAV, lines=[1], reason="wrong size"
    )
    app.state.llm = FallbackLLM([Scripted("scripted", [ask, "Done.", ask, "Done again."])])
    conversation = await start(client, store["agent"])
    first = await say(client, store["agent"], conversation["id"], "refund please")
    second = await say(client, store["agent"], conversation["id"], "did it go through?")

    assert tool_results(first)[0]["already_requested"] is False
    assert tool_results(second)[0]["already_requested"] is True
    assert tool_results(second)[0]["status"] == "pending_approval"
    assert len(await refunds_for(client, store["viewer"], "SN-48213")) == 1


async def test_a_second_conversation_cannot_refund_a_line_that_is_already_refunded(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    ask = tool_call_step(
        "request_refund", order_number="SN-48213", contact=AARAV, lines=[1], reason="again"
    )
    app.state.llm = FallbackLLM([Scripted("scripted", [ask, "Sorry, that is already requested."])])
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "refund please")

    (result,) = [m for m in turn["messages"] if m["role"] == "tool"]
    assert "does not allow" in json.loads(result["content"])["error"]
    assert len(await refunds_for(client, store["viewer"], "SN-48213")) == 1


async def test_the_database_refuses_a_second_active_refund_for_a_line(
    store: Store,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two requests pass every check at the same moment: only one may insert."""
    async with sessionmaker() as session:
        workspace = await session.scalar(select(Workspace))
        assert workspace is not None
        order = await order_service.find_order_by_number(session, workspace.id, "SN-48213")
        assert order is not None
        item = order.items[0]
        stale = await order_service.check_return(session, workspace, order.id, [item.id], now=NOW)

        # Someone else's refund lands after our checks and before our insert.
        session.add(
            Refund(
                workspace_id=workspace.id,
                order_id=order.id,
                order_item_id=item.id,
                amount_minor=item.line_total_minor,
                reason="the other request",
                status=RefundStatus.pending_approval,
            )
        )
        await session.flush()

        async def checked_before_theirs(*_: Any, **__: Any) -> Any:
            return stale

        monkeypatch.setattr(refund_service.order_service, "check_return", checked_before_theirs)
        with pytest.raises(Conflict) as raised:
            await refund_service.request_refund(
                session,
                workspace,
                order,
                [item.id],
                "wrong size",
                actor=Actor(ActorType.agent, None, "Sahayak agent"),
                conversation_id=None,
                now=NOW,
            )
        assert raised.value.code == "refund_already_requested"

        # The failed insert rolled back only itself. The session still works and the other
        # request's refund is still there.
        count = await session.scalar(
            select(func.count()).select_from(Refund).where(Refund.order_item_id == item.id)
        )
        assert count == 1


# ---- what the policy and the checks say no to ---------------------------------------------


async def test_the_policy_decides_and_nothing_the_model_says_changes_it(
    store: Store, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    harsh = "harsh.vardhan@example.com"
    async with tool_context(sessionmaker) as ctx:
        results = {
            "expired": await execute(
                ctx,
                call(
                    "request_refund",
                    order_number="SN-47802",
                    contact=harsh,
                    lines=[1],
                    reason="x y",
                ),
            ),
            "final_sale": await execute(
                ctx,
                call(
                    "request_refund",
                    order_number="SN-48105",
                    contact=ANANYA,
                    lines=[1],
                    reason="x y",
                ),
            ),
            "no_such_line": await execute(
                ctx,
                call(
                    "request_refund",
                    order_number="SN-48105",
                    contact=ANANYA,
                    lines=[9],
                    reason="x y",
                ),
            ),
            "no_lines": await execute(
                ctx,
                call(
                    "request_refund",
                    order_number="SN-48105",
                    contact=ANANYA,
                    lines=[],
                    reason="x y",
                ),
            ),
        }
        made = await ctx.session.scalar(
            select(func.count()).select_from(Refund).where(Refund.reason == "x y")
        )

    assert not any(r.ok for r in results.values())
    assert "does not allow" in json.loads(results["expired"].content)["error"]
    assert "does not allow" in json.loads(results["final_sale"].content)["error"]
    assert "line 9 does not exist" in json.loads(results["no_such_line"].content)["error"]
    assert json.loads(results["no_lines"].content)["fields"] == ["lines"]
    assert made == 0


async def test_a_stranger_cannot_get_a_refund_by_guessing_an_order_number(
    store: Store, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with tool_context(sessionmaker) as ctx:
        wrong = await run(
            ctx,
            "request_refund",
            order_number="SN-48213",
            contact="x@y.com",
            lines=[1],
            reason="abc",
        )
        missing = await run(
            ctx,
            "request_refund",
            order_number="SN-99999",
            contact="x@y.com",
            lines=[1],
            reason="abc",
        )
        silent = await run(ctx, "request_refund", order_number="SN-48213", lines=[1], reason="abc")
        made = await ctx.session.scalar(
            select(func.count()).select_from(Refund).where(Refund.reason == "abc")
        )
    assert wrong == missing  # the same answer, so this cannot probe for order numbers
    assert wrong["found"] is False
    assert silent["needs_contact"] is True
    assert made == 0


async def test_one_conversation_cannot_ask_for_unlimited_refunds(
    store: Store,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(refund_service, "MAX_LINES_PER_CONVERSATION", 1)
    async with tool_context(sessionmaker) as ctx:
        first = await run(
            ctx, "request_refund", order_number="SN-48105", contact=ANANYA, lines=[2], reason="size"
        )
        second = await execute(
            ctx,
            call(
                "request_refund", order_number="SN-47877", contact=TANVI, lines=[2], reason="size"
            ),
        )
    assert first["status"] == "processed"
    assert second.ok is False
    assert "teammate has to take over" in json.loads(second.content)["error"]


# ---- the lists ----------------------------------------------------------------------------


async def test_the_refund_list_is_filtered_paged_and_readable_by_a_viewer(
    client: httpx.AsyncClient, store: Store
) -> None:
    everything = await client.get(f"{API}/refunds", headers=bearer(store["viewer"]))
    assert everything.status_code == 200
    total = everything.json()["total"]
    assert total >= 6  # the example store comes with refunds in every state
    assert {r["status"] for r in everything.json()["items"]} <= {s.value for s in RefundStatus}

    waiting = await refunds_for(client, store["viewer"], status="pending_approval")
    assert waiting and all(r["status"] == "pending_approval" for r in waiting)

    page = await client.get(
        f"{API}/refunds", headers=bearer(store["viewer"]), params={"limit": 2, "offset": 1}
    )
    assert len(page.json()["items"]) == 2
    assert page.json()["total"] == total

    one = await client.get(f"{API}/refunds/{waiting[0]['id']}", headers=bearer(store["viewer"]))
    assert one.json() == waiting[0]
    missing = await client.get(
        f"{API}/refunds/00000000-0000-0000-0000-000000000000", headers=bearer(store["viewer"])
    )
    assert missing.status_code == 404


async def test_the_order_shows_where_its_refund_stands(
    client: httpx.AsyncClient, store: Store
) -> None:
    await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")
    order = (
        await client.get(f"{API}/orders/{waiting['order_id']}", headers=bearer(store["viewer"]))
    ).json()
    assert [r["status"] for r in order["refunds"]] == ["pending_approval"]
    assert order["refunded_minor"] == 249_900


async def test_the_conversation_carries_on_after_a_decision(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation_id, _ = await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")
    await decide(client, store["agent"], waiting["id"], "approve")

    # The customer carries on in the same conversation after the notice.
    follow_up = await say(client, store["agent"], conversation_id, "thanks")
    assert reply_of(follow_up)
    positions = [
        m["position"] for m in (await detail(client, store["viewer"], conversation_id))["messages"]
    ]
    assert positions == list(range(len(positions)))


async def test_the_audit_log_names_who_asked_and_who_decided(
    client: httpx.AsyncClient, store: Store, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await ask_for_refund(client, store["agent"], "SN-48213", AARAV)
    waiting = await the_refund_for(client, store["viewer"], "SN-48213")
    await decide(client, store["admin"], waiting["id"], "reject", note="used")
    async with sessionmaker() as session:
        events = (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.target_id == waiting["id"])
                .order_by(AuditEvent.created_at)
            )
        ).all()
    assert [e.action for e in events] == ["refund.requested", "refund.rejected"]
    assert events[0].actor_type is ActorType.agent
    assert events[1].actor_type is ActorType.user
    assert events[1].details["note"] == "used"
