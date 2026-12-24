"""A teammate answering a conversation, resolving it and giving it back to the agent."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chat_support import detail, say, start
from sahayak.models import AuditEvent
from support import API, bearer

Store = dict[str, dict[str, Any]]


async def change(
    client: httpx.AsyncClient, caller: dict[str, Any], conversation_id: str, action: str
) -> httpx.Response:
    return await client.post(
        f"{API}/conversations/{conversation_id}/state",
        headers=bearer(caller),
        json={"action": action},
    )


async def reply(
    client: httpx.AsyncClient, caller: dict[str, Any], conversation_id: str, text: str
) -> httpx.Response:
    return await client.post(
        f"{API}/conversations/{conversation_id}/reply", headers=bearer(caller), json={"text": text}
    )


async def test_a_teammate_reply_takes_the_conversation_over(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "hello")

    sent = await reply(client, store["agent"], conversation["id"], "I am looking into it myself.")

    assert sent.status_code == 201
    assert sent.json()["role"] == "assistant"
    assert sent.json()["provider"] == "staff"
    after = await detail(client, store["agent"], conversation["id"])
    assert after["status"] == "needs_human"
    assert after["handled_by"] == sent.json()["model"]
    assert after["messages"][-1]["content"] == "I am looking into it myself."


async def test_the_agent_stays_quiet_while_a_teammate_has_the_conversation(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await reply(client, store["agent"], conversation["id"], "Hi, this is Riya.")

    turn = await say(client, store["agent"], conversation["id"], "Where is my parcel?")

    assert turn["messages"] == []
    assert turn["status"] == "needs_human"
    after = await detail(client, store["agent"], conversation["id"])
    assert [m["role"] for m in after["messages"]] == ["assistant", "user"]


async def test_handing_back_lets_the_agent_answer_again(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await reply(client, store["agent"], conversation["id"], "One moment please.")

    back = await change(client, store["agent"], conversation["id"], "hand_back")

    assert back.status_code == 200
    assert back.json()["status"] == "open"
    assert back.json()["handled_by"] is None
    turn = await say(client, store["agent"], conversation["id"], "hello")
    assert any(m["role"] == "assistant" for m in turn["messages"])


async def test_resolving_and_a_new_message_reopening(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await say(client, store["agent"], conversation["id"], "hello")

    done = await change(client, store["agent"], conversation["id"], "resolve")

    assert done.status_code == 200
    assert done.json()["resolved_at"] is not None
    await say(client, store["agent"], conversation["id"], "one more thing")
    assert (await detail(client, store["agent"], conversation["id"]))["resolved_at"] is None


async def test_taking_over_without_writing(client: httpx.AsyncClient, store: Store) -> None:
    conversation = await start(client, store["agent"])

    taken = await change(client, store["agent"], conversation["id"], "take_over")

    assert taken.json()["status"] == "needs_human"
    assert taken.json()["handled_by"]
    assert taken.json()["handoff_reason"].startswith("Taken over by")


async def test_a_viewer_cannot_reply_or_change_the_state(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])

    assert (await reply(client, store["viewer"], conversation["id"], "hi")).status_code == 403
    assert (await change(client, store["viewer"], conversation["id"], "resolve")).status_code == 403


async def test_an_unknown_action_and_an_empty_reply_are_refused(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])

    assert (await change(client, store["agent"], conversation["id"], "delete")).status_code == 422
    assert (await reply(client, store["agent"], conversation["id"], "")).status_code == 422


async def test_each_change_is_written_to_the_audit_log(
    client: httpx.AsyncClient, store: Store, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    conversation = await start(client, store["agent"])
    await reply(client, store["agent"], conversation["id"], "Hello.")
    await change(client, store["agent"], conversation["id"], "resolve")
    await change(client, store["agent"], conversation["id"], "hand_back")

    async with sessionmaker() as session:
        actions = set(
            await session.scalars(
                select(AuditEvent.action).where(AuditEvent.action.like("conversation.%"))
            )
        )

    assert {
        "conversation.staff_reply",
        "conversation.resolved",
        "conversation.handed_back",
    } <= actions
