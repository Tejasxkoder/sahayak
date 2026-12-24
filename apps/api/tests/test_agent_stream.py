"""The streaming chat route: the same turn as the plain one, delivered as server-sent events."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from chat_support import AARAV_EMAIL, detail, reply_of, say, start
from llm_fakes import Scripted, err
from sahayak.agent.stream import CONSOLE_EVENTS, turn_events
from sahayak.llm import FallbackLLM, TextDelta
from sahayak.llm.mock import MockProvider
from sahayak.models import Workspace
from support import API, NOW, bearer

Store = dict[str, dict[str, Any]]
Event = tuple[str, dict[str, Any]]


def parse(body: str) -> list[Event]:
    events: list[Event] = []
    for block in body.strip().split("\n\n"):
        lines = block.split("\n")
        assert lines[0].startswith("event: "), block
        assert lines[1].startswith("data: "), block
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


async def stream(
    client: httpx.AsyncClient, caller: dict[str, Any], conversation_id: str, text: str
) -> tuple[httpx.Response, list[Event]]:
    response = await client.post(
        f"{API}/conversations/{conversation_id}/messages/stream",
        headers=bearer(caller),
        json={"text": text},
    )
    events = parse(response.text) if response.status_code == 200 else []
    return response, events


def names(events: list[Event]) -> list[str]:
    return [name for name, _ in events]


async def test_a_streamed_turn_arrives_as_events_ending_with_the_whole_turn(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    response, events = await stream(client, store["agent"], conversation["id"], "Hello")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"

    assert names(events)[0] == "user_message"
    assert names(events)[-1] == "done"
    assert set(names(events)[1:-1]) == {"token"}

    done = events[-1][1]
    spoken = "".join(data["text"] for name, data in events if name == "token")
    assert spoken == reply_of(done)
    assert done["status"] == "open"
    assert done["user_message"]["content"] == "Hello"


async def test_tool_calls_are_announced_while_they_happen(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    _, events = await stream(
        client, store["agent"], conversation["id"], f"return SN-48213, my email is {AARAV_EMAIL}"
    )
    order = names(events)
    assert order[0] == "user_message"
    assert order.index("tool_call") < order.index("tool_result") < order.index("token")
    call = next(data for name, data in events if name == "tool_call")
    assert call["name"] == "check_return_policy"
    assert call["arguments"] == {"order_number": "SN-48213", "contact": AARAV_EMAIL}
    result = next(data for name, data in events if name == "tool_result")
    assert result["ok"] is True
    # The events say that a tool ran, not what it returned. That is in the final `done`.
    assert "content" not in result
    assert "can be returned" in reply_of(events[-1][1])


async def test_a_streamed_turn_is_saved_exactly_like_a_plain_one(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    await stream(client, store["agent"], conversation["id"], "get me a manager")
    shown = await detail(client, store["viewer"], conversation["id"])
    assert [m["role"] for m in shown["messages"]] == ["user", "assistant", "tool", "assistant"]
    assert shown["status"] == "needs_human"
    assert shown["title"] == "get me a manager"

    # And the conversation carries on afterwards, in either way.
    again = await say(client, store["agent"], conversation["id"], "Hello")
    assert again["user_message"]["position"] == 4


async def test_when_every_model_fails_the_stream_ends_with_an_error_event(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    app.state.llm = FallbackLLM([Scripted("openrouter", [err("openrouter", "unavailable")])])
    conversation = await start(client, store["agent"])
    response, events = await stream(client, store["agent"], conversation["id"], "Hello")
    assert response.status_code == 200  # the stream had already started
    assert names(events) == ["user_message", "error"]
    assert events[-1][1]["code"] == "llm_unavailable"
    assert (await detail(client, store["agent"], conversation["id"]))["message_count"] == 0


async def test_a_model_that_fails_midway_makes_the_listener_start_the_answer_over(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    cut_off = Scripted("openrouter", [("Sure, I can he", err("openrouter", "unavailable"))])
    app.state.llm = FallbackLLM([cut_off, MockProvider()])
    conversation = await start(client, store["agent"])
    _, events = await stream(client, store["agent"], conversation["id"], "Hello")

    order = names(events)
    assert order.count("reset") == 1
    assert events[order.index("reset")][1] == {"provider": "openrouter"}
    # Whatever came before the reset is thrown away. What comes after is the real answer.
    after = events[order.index("reset") + 1 :]
    spoken = "".join(data["text"] for name, data in after if name == "token")
    done = events[-1][1]
    assert spoken == reply_of(done)
    assert "Sure, I can he" not in reply_of(done)
    assert done["messages"][-1]["provider"] == "mock"


async def test_a_conversation_that_does_not_exist_is_a_plain_404_not_a_stream(
    client: httpx.AsyncClient, store: Store
) -> None:
    response, _ = await stream(client, store["agent"], str(uuid.uuid4()), "Hello")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "conversation_not_found"


async def test_a_viewer_cannot_stream_and_a_bad_message_is_rejected_before_it_starts(
    client: httpx.AsyncClient, store: Store
) -> None:
    conversation = await start(client, store["agent"])
    viewer, _ = await stream(client, store["viewer"], conversation["id"], "Hello")
    assert viewer.status_code == 403
    empty, _ = await stream(client, store["agent"], conversation["id"], "   ")
    assert empty.status_code == 422
    anonymous = await client.post(
        f"{API}/conversations/{conversation['id']}/messages/stream", json={"text": "x"}
    )
    assert anonymous.status_code == 401


async def test_the_stream_is_documented_in_the_openapi_schema(
    client: httpx.AsyncClient,
) -> None:
    schema = (await client.get("/openapi.json")).json()
    operation = schema["paths"][f"{API}/conversations/{{conversation_id}}/messages/stream"]["post"]
    assert "text/event-stream" in operation["responses"]["200"]["content"]


async def test_a_reader_that_goes_away_cancels_the_turn_and_nothing_is_saved(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class Stuck:
        """Says a few words, then waits for ever, like a provider that has stopped answering."""

        name, model = "stuck", "stuck-1"

        async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            yield TextDelta("Sure, I can ")
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            yield  # pragma: no cover

    conversation = await start(client, store["agent"])
    async with app.state.sessionmaker() as session:
        workspace_id = await session.scalar(select(Workspace.id))
    events = turn_events(
        sessionmaker=app.state.sessionmaker,
        workspace_id=workspace_id,
        conversation_id=uuid.UUID(conversation["id"]),
        text="Hello",
        llm=FallbackLLM([Stuck()]),
        max_steps=6,
        now=NOW,
        forward=CONSOLE_EVENTS,
        finish=lambda conversation, result: {},
    )
    assert (await anext(events)).startswith("event: user_message")
    assert (await anext(events)).startswith("event: token")
    await asyncio.wait_for(started.wait(), 5)

    await events.aclose()  # what the server does when the browser tab is closed
    await asyncio.wait_for(cancelled.wait(), 5)

    assert (await detail(client, store["agent"], conversation["id"]))["message_count"] == 0
