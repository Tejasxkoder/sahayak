"""The admin endpoints that show which AI providers are working."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from chat_support import say, start
from llm_fakes import Clock, Scripted, err
from sahayak.llm import FallbackLLM
from sahayak.llm.mock import MockProvider
from support import API, bearer

Store = dict[str, dict[str, Any]]


@pytest.mark.parametrize(("method", "path"), [("get", "/llm/status"), ("post", "/llm/check")])
async def test_only_admins_may_look_at_the_providers(
    client: httpx.AsyncClient, team: Store, method: str, path: str
) -> None:
    send = getattr(client, method)
    assert (await send(f"{API}{path}")).status_code == 401
    for role in ("viewer", "agent"):
        refused = await send(f"{API}{path}", headers=bearer(team[role]))
        assert refused.status_code == 403, role
    for role in ("admin", "owner"):
        allowed = await send(f"{API}{path}", headers=bearer(team[role]))
        assert allowed.status_code == 200, role


async def test_status_lists_the_providers_in_the_order_they_are_tried(
    client: httpx.AsyncClient, team: Store
) -> None:
    response = await client.get(f"{API}/llm/status", headers=bearer(team["admin"]))
    assert response.json() == [
        {
            "name": "mock",
            "model": "mock-1",
            "state": "ready",
            "cooling_seconds": 0,
            "last_error": None,
        }
    ]


async def test_status_shows_a_provider_that_is_cooling_down_and_one_with_no_key(
    app: FastAPI, client: httpx.AsyncClient, store: Store
) -> None:
    clock = Clock()
    app.state.llm = FallbackLLM(
        [
            Scripted("openrouter", [err("openrouter", "rate_limited", retry_after=120)]),
            MockProvider(),
        ],
        not_configured=("google",),
        clock=clock,
    )
    conversation = await start(client, store["agent"])
    turn = await say(client, store["agent"], conversation["id"], "Hello")
    assert turn["messages"][-1]["provider"] == "mock"  # OpenRouter's limit was hit, mock answered

    status = (await client.get(f"{API}/llm/status", headers=bearer(store["admin"]))).json()
    assert status == [
        {
            "name": "openrouter",
            "model": "scripted-1",
            "state": "cooling_down",
            "cooling_seconds": 120,
            "last_error": "rate_limited",
        },
        {
            "name": "mock",
            "model": "mock-1",
            "state": "ready",
            "cooling_seconds": 0,
            "last_error": None,
        },
        {
            "name": "google",
            "model": None,
            "state": "not_configured",
            "cooling_seconds": 0,
            "last_error": None,
        },
    ]

    clock.now += 121  # the cooldown is over
    status = (await client.get(f"{API}/llm/status", headers=bearer(store["admin"]))).json()
    assert status[0]["state"] == "ready"


async def test_check_asks_every_provider_and_says_which_one_failed_and_why(
    app: FastAPI, client: httpx.AsyncClient, team: Store
) -> None:
    app.state.llm = FallbackLLM(
        [Scripted("openrouter", [err("openrouter", "auth")]), MockProvider()],
        not_configured=("groq",),
    )
    response = await client.post(f"{API}/llm/check", headers=bearer(team["owner"]))
    results = response.json()
    assert [(r["name"], r["ok"], r["error"]) for r in results] == [
        ("openrouter", False, "auth"),
        ("mock", True, None),
        ("groq", False, "not_configured"),
    ]
    assert results[0]["detail"] == "nope"
    assert results[1]["latency_ms"] is not None
