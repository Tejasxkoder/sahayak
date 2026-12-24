"""Helpers for the conversation and agent tests."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sahayak.agent.tools import ToolContext
from sahayak.llm import ToolCall
from sahayak.models import Channel, Customer, Workspace
from sahayak.services import conversations as conversation_service
from support import API, NOW, bearer

# Aarav Mehta is the first named customer in the example data, so his phone ends in 00100.
AARAV_EMAIL = "aarav.mehta@example.com"
AARAV_PHONE = "+91 90000 00100"


async def customer_named(client: httpx.AsyncClient, caller: dict[str, Any], name: str) -> dict:
    found = await client.get(f"{API}/customers", headers=bearer(caller), params={"q": name})
    assert found.status_code == 200, found.text
    (customer,) = [c for c in found.json()["items"] if c["name"] == name]
    return customer


async def start(client: httpx.AsyncClient, caller: dict[str, Any], **body: Any) -> dict[str, Any]:
    response = await client.post(f"{API}/conversations", headers=bearer(caller), json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def say(
    client: httpx.AsyncClient, caller: dict[str, Any], conversation_id: str, text: str
) -> dict[str, Any]:
    response = await client.post(
        f"{API}/conversations/{conversation_id}/messages",
        headers=bearer(caller),
        json={"text": text},
    )
    assert response.status_code == 200, response.text
    return response.json()


def reply_of(turn: dict[str, Any]) -> str:
    """What the customer reads: the last thing the agent said."""
    assistant = [m for m in turn["messages"] if m["role"] == "assistant" and m["content"]]
    assert assistant, turn
    return assistant[-1]["content"]


def tools_used(turn: dict[str, Any]) -> list[str]:
    return [call["name"] for m in turn["messages"] for call in m["tool_calls"]]


def tool_results(turn: dict[str, Any]) -> list[dict[str, Any]]:
    return [json.loads(m["content"]) for m in turn["messages"] if m["role"] == "tool"]


async def detail(
    client: httpx.AsyncClient, caller: dict[str, Any], conversation_id: str
) -> dict[str, Any]:
    response = await client.get(f"{API}/conversations/{conversation_id}", headers=bearer(caller))
    assert response.status_code == 200, response.text
    return response.json()


@asynccontextmanager
async def tool_context(
    sessionmaker: async_sessionmaker[AsyncSession], *, customer_email: str | None = None
) -> AsyncIterator[ToolContext]:
    """What a tool needs to run: a session, the store, a conversation and, if known, who is
    chatting. The clock is the pinned one the store tests use."""
    async with sessionmaker() as session:
        workspace = await session.scalar(select(Workspace))
        assert workspace is not None
        customer = None
        if customer_email:
            customer = await session.scalar(
                select(Customer).where(
                    Customer.workspace_id == workspace.id, Customer.email == customer_email
                )
            )
            assert customer is not None
        conversation = await conversation_service.create_conversation(
            session,
            workspace.id,
            customer_id=customer.id if customer else None,
            channel=Channel.chat,
            language=None,
        )
        yield ToolContext(session, workspace, conversation, customer, NOW)


def call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id="call_1", name=name, arguments=arguments)
