"""Conversations end to end: the API, the agent loop and the database, with the scripted mock
model standing in for a real one."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chat_support import (
    AARAV_EMAIL,
    customer_named,
    detail,
    reply_of,
    say,
    start,
    tool_results,
    tools_used,
)
from llm_fakes import Scripted, err, tool_call_step
from sahayak.agent.graph import GIVE_UP_TEXT
from sahayak.agent.runtime import HISTORY_LIMIT, recent_history
from sahayak.api.deps import get_now
from sahayak.llm import FallbackLLM
from sahayak.llm.mock import MockProvider
from sahayak.models import AuditEvent, Message, MessageRole
from support import API, NOW, add_member, bearer, register

Store = dict[str, dict[str, Any]]


def use_llm(app: FastAPI, *providers: Any, not_configured: tuple[str, ...] = ()) -> None:
    app.state.llm = FallbackLLM(list(providers), not_configured=not_configured)


# ---- starting a conversation --------------------------------------------------------------


async def test_an_agent_can_start_a_conversation(client: httpx.AsyncClient, store: Store) -> None:
    conversation = await start(client, store["agent"])
    assert conversation["status"] == "open"
    assert conversation["channel"] == "chat"
    assert conversation["customer"] is None
    assert conversation["message_count"] == 0
    assert conversation["title"] is None


async def test_a_conversation_can_belong_to_a_known_customer(
    client: httpx.AsyncClient, store: Store
) -> None:
    aarav = await customer_named(client, store["owner"], "Aarav Mehta")
    conversation = await start(client, store["agent"], customer_id=aarav["id"], channel="voice")
    assert conversation["customer"] == {"id": aarav["id"], "name": "Aarav Mehta"}
    assert conversation["channel"] == "voice"


async def test_a_viewer_cannot_start_or_speak_in_a_conversation(
    client: httpx.AsyncClient, store: Store
) -> None:
    refused = await client.post(f"{API}/conversations", headers=bearer(store["viewer"]), json={})
    assert refused.status_code == 403
    conversation = await start(client, store["agent"])
    spoken = await client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        headers=bearer(store["viewer"]),
        json={"text": "hello"},
    )
    assert spoken.status_code == 403
    assert spoken.json()["error"]["code"] == "insufficient_role"


async def test_an_unknown_customer_is_a_404(client: httpx.AsyncClient, store: Store) -> None:
    response = await client.post(
        f"{API}/conversations",
        headers=bearer(store["agent"]),
        json={"customer_id": str(uuid.uuid4())},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "customer_not_found"


async def test_a_customer_of_another_workspace_is_a_404(
    client: httpx.AsyncClient, store: Store
) -> None:
    aarav = await customer_named(client, store["owner"], "Aarav Mehta")
    other = await register(client, email="owner@other.in", workspace_name="Other")
    response = await client.post(
        f"{API}/conversations", headers=bearer(other), json={"customer_id": aarav["id"]}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "customer_not_found"


@pytest.mark.parametrize("body", [{"channel": "fax"}, {"language": "klingon"}])
async def test_bad_conversation_settings_are_rejected(
    client: httpx.AsyncClient, store: Store, body: dict[str, str]
) -> None:
    response = await client.post(f"{API}/conversations", headers=bearer(store["agent"]), json=body)
    assert response.status_code == 422


# ---- a customer who is not known ----------------------------------------------------------


async def test_a_stranger_must_prove_who_they_are_before_an_order_is_shown(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    first = await say(client, store["agent"], conversation["id"], "I want to return order SN-48213")
    assert tools_used(first) == ["check_return_policy"]
    assert tool_results(first)[0]["needs_contact"] is True
    assert "email or phone" in reply_of(first)
    assert "₹2,499" not in json.dumps(first)  # nothing about the order has leaked

    second = await say(
        client, store["agent"], conversation["id"], f"It is {AARAV_EMAIL}, please check"
    )
    assert tools_used(second) == ["check_return_policy"]
    reply = reply_of(second)
    assert "SN-48213 can be returned" in reply
    assert "₹2,499" in reply
    assert "6 day(s) left" in reply
    assert "teammate has to approve" in reply  # over the auto-approve limit


async def test_a_wrong_email_gets_the_same_answer_as_an_order_that_does_not_exist(
    client: httpx.AsyncClient, store: Store
) -> None:
    async def ask(order: str) -> tuple[str, dict[str, Any]]:
        conversation = await start(client, store["agent"])
        turn = await say(
            client, store["agent"], conversation["id"], f"return {order} nobody@example.com"
        )
        return reply_of(turn), tool_results(turn)[0]

    wrong_email = await ask("SN-48213")
    no_such_order = await ask("SN-99999")
    assert wrong_email == no_such_order
    assert "could not find that order" in wrong_email[0]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "mera order SN-48213 wapas karna hai, email aarav.mehta@example.com",
            "return ho sakta hai",  # Hinglish in, Hinglish out
        ),
        (
            "मेरा ऑर्डर SN-48213 वापस करना है aarav.mehta@example.com",
            "वापस हो सकता है",  # Hindi in, Hindi out
        ),
        (
            "Please refund order SN-48213, my email is aarav.mehta@example.com",
            "can be returned",
        ),
    ],
)
async def test_the_agent_answers_in_the_language_it_was_spoken_to(
    client: httpx.AsyncClient, store: Store, message: str, expected: str
) -> None:
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], message)
    assert expected in reply_of(turn)
    assert "₹2,499" in reply_of(turn)


async def test_a_phone_number_works_as_proof_too(client: httpx.AsyncClient, store: Store) -> None:
    conversation = await start(client, store["agent"])
    turn = await say(
        client, store["agent"], conversation["id"], "status of SN-48213, phone 90000 00100"
    )
    assert tool_results(turn)[0]["found"] is True
    assert "SN-48213 is delivered" in reply_of(turn)


async def test_a_question_that_needs_no_tool_gets_a_plain_answer(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "Hello")
    assert tools_used(turn) == []
    assert [m["role"] for m in turn["messages"]] == ["assistant"]
    assert "What do you need?" in reply_of(turn)
    assert turn["status"] == "open"


# ---- a customer who is known --------------------------------------------------------------


async def test_a_known_customer_can_ask_about_their_own_orders_without_proof(
    client: httpx.AsyncClient, store: Store
) -> None:
    aarav = await customer_named(client, store["owner"], "Aarav Mehta")
    conversation = await start(client, store["agent"], customer_id=aarav["id"])
    turn = await say(client, store["agent"], conversation["id"], "Where is my order SN-48213?")
    assert tools_used(turn) == ["get_order"]
    assert "Order SN-48213 is delivered. Total ₹2,499. Items: Linen Kurta x1." in reply_of(turn)


async def test_a_known_customer_cannot_ask_about_someone_elses_order(
    client: httpx.AsyncClient, store: Store
) -> None:
    aarav = await customer_named(client, store["owner"], "Aarav Mehta")
    conversation = await start(client, store["agent"], customer_id=aarav["id"])
    turn = await say(client, store["agent"], conversation["id"], "Where is my order SN-48190?")
    assert tool_results(turn)[0]["found"] is False
    assert "needs_contact" not in tool_results(turn)[0]
    assert "could not find that order" in reply_of(turn)
    assert "Gurugram" not in json.dumps(turn)


# ---- handing over to a person -------------------------------------------------------------


async def test_asking_for_a_human_hands_the_conversation_over(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    turn = await say(
        client, store["agent"], conversation["id"], "I want to talk to a human, this is useless"
    )
    assert tools_used(turn) == ["handoff_to_human"]
    assert turn["status"] == "needs_human"
    assert "asked a teammate" in reply_of(turn)

    shown = await detail(client, store["viewer"], conversation["id"])
    assert shown["status"] == "needs_human"
    assert shown["handoff_reason"] == "I want to talk to a human, this is useless"

    audit = await client.get(
        f"{API}/audit", headers=bearer(store["admin"]), params={"action": "conversation.handoff"}
    )
    (event,) = audit.json()["items"]
    assert event["actor_type"] == "agent"
    assert event["target_id"] == conversation["id"]


async def test_the_conversation_list_can_show_only_those_waiting_for_a_person(
    client: httpx.AsyncClient, store: Store
) -> None:
    calm = await start(client, store["agent"])
    angry = await start(client, store["agent"])
    await say(client, store["agent"], calm["id"], "Hello")
    await say(client, store["agent"], angry["id"], "get me a manager")

    waiting = await client.get(
        f"{API}/conversations", headers=bearer(store["viewer"]), params={"status": "needs_human"}
    )
    assert [c["id"] for c in waiting.json()["items"]] == [angry["id"]]
    assert waiting.json()["total"] == 1


# ---- what is saved ------------------------------------------------------------------------


async def test_every_step_of_a_turn_is_saved_in_order(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "return SN-48213")
    await say(client, store["agent"], conversation["id"], f"my email is {AARAV_EMAIL}")

    shown = await detail(client, store["viewer"], conversation["id"])
    messages = shown["messages"]
    assert [m["position"] for m in messages] == list(range(len(messages)))
    assert [m["role"] for m in messages] == [
        "user", "assistant", "tool", "assistant",  # asks for proof
        "user", "assistant", "tool", "assistant",  # answers
    ]  # fmt: skip
    assert messages[1]["tool_calls"][0]["name"] == "check_return_policy"
    assert messages[2]["tool_call_id"] == messages[1]["tool_calls"][0]["id"]
    assert messages[2]["tool_name"] == "check_return_policy"
    assert shown["message_count"] == 8
    assert shown["title"] == "return SN-48213"


async def test_the_model_and_its_cost_are_recorded_on_what_it_wrote(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "Hello")
    assert turn["user_message"]["provider"] is None
    (reply,) = turn["messages"]
    assert reply["provider"] == "mock"
    assert reply["model"] == "mock-1"
    assert reply["prompt_tokens"] > 0
    assert reply["completion_tokens"] > 0
    assert reply["latency_ms"] == 1


async def test_the_title_is_the_first_thing_the_customer_said(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "  Hello\n   there  ")
    await say(client, store["agent"], conversation["id"], "second message")
    assert (await detail(client, store["viewer"], conversation["id"]))["title"] == "Hello there"

    long = await start(client, store["agent"])
    await say(client, store["agent"], long["id"], "hello " * 300)
    title = (await detail(client, store["viewer"], long["id"]))["title"]
    assert len(title) <= 80
    assert title.startswith("hello hello")


async def test_the_provider_private_extras_never_leave_the_api(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "status of SN-48213 " + AARAV_EMAIL)
    shown = await detail(client, store["viewer"], conversation["id"])
    for message in shown["messages"]:
        for tool_call in message["tool_calls"]:
            assert set(tool_call) == {"id", "name", "arguments"}


# ---- listing, reading, isolation ----------------------------------------------------------


async def test_conversations_are_listed_by_most_recent_activity_and_paged(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    ids = [(await start(client, store["agent"]))["id"] for _ in range(3)]
    # Speak in the order 1, 0, 2 at different moments, so the order is not the creation order.
    for hour, index in enumerate([1, 0, 2]):
        app.dependency_overrides[get_now] = lambda hour=hour: NOW + timedelta(hours=hour)
        await say(client, store["agent"], ids[index], "Hello")

    listing = await client.get(f"{API}/conversations", headers=bearer(store["viewer"]))
    body = listing.json()
    assert [c["id"] for c in body["items"]] == [ids[2], ids[0], ids[1]]
    assert body["total"] == 3
    assert all(c["message_count"] == 2 for c in body["items"])

    page = await client.get(
        f"{API}/conversations", headers=bearer(store["viewer"]), params={"limit": 1, "offset": 1}
    )
    assert [c["id"] for c in page.json()["items"]] == [ids[0]]
    assert page.json()["total"] == 3


async def test_conversations_can_be_filtered_by_customer(
    client: httpx.AsyncClient, store: Store
) -> None:
    aarav = await customer_named(client, store["owner"], "Aarav Mehta")
    mine = await start(client, store["agent"], customer_id=aarav["id"])
    await start(client, store["agent"])
    listing = await client.get(
        f"{API}/conversations",
        headers=bearer(store["viewer"]),
        params={"customer_id": aarav["id"]},
    )
    assert [c["id"] for c in listing.json()["items"]] == [mine["id"]]
    assert listing.json()["items"][0]["customer"]["name"] == "Aarav Mehta"


async def test_a_viewer_can_read_but_not_write(client: httpx.AsyncClient, store: Store) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "Hello")
    assert (await detail(client, store["viewer"], conversation["id"]))["message_count"] == 2
    listing = await client.get(f"{API}/conversations", headers=bearer(store["viewer"]))
    assert listing.status_code == 200


async def test_conversations_belong_to_their_workspace(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "Hello")
    other = await register(client, email="owner@other.in", workspace_name="Other")

    assert (
        await client.get(f"{API}/conversations/{conversation['id']}", headers=bearer(other))
    ).status_code == 404
    spoken = await client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        headers=bearer(other),
        json={"text": "hi"},
    )
    assert spoken.status_code == 404
    assert spoken.json()["error"]["code"] == "conversation_not_found"
    listing = await client.get(f"{API}/conversations", headers=bearer(other))
    assert listing.json()["items"] == []


async def test_a_conversation_that_does_not_exist_is_a_404(
    client: httpx.AsyncClient, store: Store
) -> None:
    response = await client.get(
        f"{API}/conversations/{uuid.uuid4()}", headers=bearer(store["viewer"])
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "conversation_not_found"
    assert (
        await client.get(f"{API}/conversations/not-a-uuid", headers=bearer(store["viewer"]))
    ).status_code == 422


async def test_you_must_be_signed_in(client: httpx.AsyncClient, store: Store) -> None:
    conversation = await start(client, store["agent"])
    assert (await client.get(f"{API}/conversations")).status_code == 401
    assert (
        await client.post(f"{API}/conversations/{conversation['id']}/messages", json={"text": "x"})
    ).status_code == 401


@pytest.mark.parametrize("text", ["", "   \n", "x" * 2001])
async def test_a_message_must_have_something_in_it_and_not_too_much(
    client: httpx.AsyncClient, store: Store, text: str
) -> None:
    conversation = await start(client, store["agent"])
    response = await client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        headers=bearer(store["agent"]),
        json={"text": text},
    )
    assert response.status_code == 422
    assert (await detail(client, store["agent"], conversation["id"]))["message_count"] == 0


# ---- when the AI model fails --------------------------------------------------------------


async def test_when_every_model_fails_the_customers_message_is_not_kept(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    use_llm(app, Scripted("openrouter", [err("openrouter", "rate_limited")]))
    conversation = await start(client, store["agent"])
    response = await client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        headers=bearer(store["agent"]),
        json={"text": "Hello"},
    )
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "llm_unavailable"
    assert error["details"] == [{"provider": "openrouter", "outcome": "rate_limited"}]
    # Nothing is half-saved, so sending the same message again is safe.
    shown = await detail(client, store["agent"], conversation["id"])
    assert shown["message_count"] == 0
    assert shown["title"] is None


async def test_with_no_model_set_up_the_error_says_what_to_do(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    use_llm(app, not_configured=("openrouter", "groq", "google"))
    conversation = await start(client, store["agent"])
    response = await client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        headers=bearer(store["agent"]),
        json={"text": "Hello"},
    )
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "llm_not_configured"
    assert "SAHAYAK_OPENROUTER_API_KEY" in error["message"]
    assert [d["outcome"] for d in error["details"]] == ["not_configured"] * 3


async def test_the_next_model_answers_when_the_first_one_fails(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    broken = Scripted("openrouter", [err("openrouter", "unavailable")])
    use_llm(app, broken, MockProvider())
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "Hello")
    assert broken.calls == 1
    assert turn["messages"][-1]["provider"] == "mock"
    assert "What do you need?" in reply_of(turn)


# ---- a model that never stops asking for tools --------------------------------------------


async def test_a_model_that_loops_is_stopped_and_a_person_is_asked_to_help(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    looping = Scripted(
        "scripted", [tool_call_step("get_order", order_number="SN-48213", contact=AARAV_EMAIL)]
    )
    use_llm(app, looping)
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "check my order")

    max_steps = 6  # the default
    assert looping.calls == max_steps
    assert turn["status"] == "needs_human"
    assert reply_of(turn) == GIVE_UP_TEXT
    assert turn["messages"][-1]["provider"] == "Sahayak agent"

    shown = await detail(client, store["viewer"], conversation["id"])
    assert shown["status"] == "needs_human"
    assert shown["handoff_reason"] == "the assistant could not finish the request"

    # Every tool call has an answer, or the provider would refuse the next turn.
    asked = [c["id"] for m in shown["messages"] for c in m["tool_calls"]]
    answered = [m["tool_call_id"] for m in shown["messages"] if m["role"] == "tool"]
    assert len(asked) == max_steps
    assert answered == asked


async def test_the_conversation_still_works_after_the_agent_gave_up(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    use_llm(app, Scripted("scripted", [tool_call_step("get_order", order_number="SN-1")]))
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "check my order")

    sent_to_model: list[list[Any]] = []

    class Recorder(MockProvider):
        async def stream(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
            sent_to_model.append(list(messages))
            async for item in super().stream(messages, *args, **kwargs):
                yield item

    use_llm(app, Recorder())
    turn = await say(client, store["agent"], conversation["id"], "Hello")
    assert "What do you need?" in reply_of(turn)

    history = sent_to_model[0]
    answered = {m.tool_call_id for m in history if m.role == "tool"}
    asked = {c.id for m in history for c in m.tool_calls}
    assert asked and asked == answered


async def test_a_model_that_invents_a_huge_tool_name_cannot_break_the_save(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    # Postgres refuses text that is longer than its column, where SQLite does not.
    name = "do_everything_" * 30
    use_llm(
        app,
        Scripted("scripted", [tool_call_step(name), "Sorry, I cannot do that."]),
    )
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "do it")
    assert reply_of(turn) == "Sorry, I cannot do that."
    assert tool_results(turn)[0]["error"].startswith("there is no tool called do_everything_")
    shown = await detail(client, store["viewer"], conversation["id"])
    assert len(shown["messages"][2]["tool_name"]) == 64


# ---- how much history the model sees ------------------------------------------------------


def row(position: int, role: MessageRole) -> Message:
    return Message(position=position, role=role, content=str(position))


def test_short_histories_are_sent_whole() -> None:
    rows = [row(0, MessageRole.user), row(1, MessageRole.assistant)]
    assert recent_history(rows) == rows


def test_a_long_history_is_cut_so_it_starts_with_the_customer() -> None:
    rows = []
    for turn in range(30):
        start_at = turn * 3
        rows += [
            row(start_at, MessageRole.user),
            row(start_at + 1, MessageRole.assistant),
            row(start_at + 2, MessageRole.tool),
        ]
    kept = recent_history(rows)
    assert len(kept) <= HISTORY_LIMIT
    assert kept[0].role is MessageRole.user
    assert kept[-1] is rows[-1]
    # The cut never separates a tool result from the call it answers.
    assert kept == rows[len(rows) - len(kept) :]


def test_a_history_with_no_customer_message_to_start_from_is_dropped() -> None:
    rows = [row(n, MessageRole.assistant) for n in range(HISTORY_LIMIT + 5)]
    assert recent_history(rows) == []


async def test_the_model_sees_the_earlier_turns(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    seen: list[list[Any]] = []

    class Recorder(MockProvider):
        async def stream(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
            seen.append(list(messages))
            async for item in super().stream(messages, *args, **kwargs):
                yield item

    use_llm(app, Recorder())
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "Hello")
    await say(client, store["agent"], conversation["id"], "return SN-48213")

    roles = [m.role for m in seen[-2]]  # the model's second look at the second turn is the last
    assert seen[0][0].role == "system"
    assert "StyleNest" in seen[0][0].content
    assert "14 December 2026" in seen[0][0].content
    first_turn_texts = [m.content for m in seen[-1] if m.role == "user"]
    assert first_turn_texts == ["Hello", "return SN-48213"]
    assert roles[0] == "system"


# ---- nothing leaks between turns ----------------------------------------------------------


async def test_a_turn_that_fails_halfway_leaves_nothing_behind(
    app: FastAPI,
    client: httpx.AsyncClient,
    store: Store,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    # The model asks for a handover (which changes the conversation and writes an audit record),
    # and then every model fails on the next step. None of it may be kept.
    use_llm(
        app,
        Scripted(
            "scripted",
            [tool_call_step("handoff_to_human", reason="wants a person"), err("scripted", "auth")],
        ),
    )
    conversation = await start(client, store["agent"])
    response = await client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        headers=bearer(store["agent"]),
        json={"text": "get me a manager"},
    )
    assert response.status_code == 503

    shown = await detail(client, store["agent"], conversation["id"])
    assert shown["status"] == "open"
    assert shown["handoff_reason"] is None
    assert shown["message_count"] == 0
    async with sessionmaker() as session:
        handoffs = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "conversation.handoff")
        )
    assert handoffs == 0


async def test_a_finished_turn_saves_everything_at_once(
    client: httpx.AsyncClient,
    store: Store,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "get me a manager")
    async with sessionmaker() as session:
        messages = await session.scalar(select(func.count()).select_from(Message))
        handoffs = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "conversation.handoff")
        )
    assert messages == 4  # the customer, the tool call, its result and the reply
    assert handoffs == 1


async def test_two_members_can_talk_in_one_workspace_without_mixing_conversations(
    client: httpx.AsyncClient, store: Store
) -> None:
    await add_member(client, store["owner"], "agent2@stylenest.in", "agent")
    first = await start(client, store["agent"])
    second = await start(client, store["agent"])
    await say(client, store["agent"], first["id"], "return SN-48213")
    await say(client, store["agent"], second["id"], "Hello")
    one = await detail(client, store["viewer"], first["id"])
    two = await detail(client, store["viewer"], second["id"])
    assert one["message_count"] == 4
    assert two["message_count"] == 2
    assert {m["id"] for m in one["messages"]}.isdisjoint({m["id"] for m in two["messages"]})
