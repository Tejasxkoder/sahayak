"""The public API, API keys, and the limits: who may call, what they see, how fast."""

from __future__ import annotations

import json
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chat_support import AARAV_EMAIL, call, tool_context
from sahayak.agent.tools import MAX_FAILED_LOOKUPS, execute
from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.ratelimit import RateLimiter
from sahayak.models import ConversationStatus
from sahayak.services.chat_token import create_chat_token, read_chat_token
from support import API, NOW, PASSWORD, bearer

Store = dict[str, dict[str, Any]]
PUBLIC = f"{API}/public"
SHOP = "https://shop.example.com"


async def make_key(
    client: httpx.AsyncClient, caller: dict[str, Any], kind: str = "secret", **extra: Any
) -> dict[str, Any]:
    body = {"name": f"{kind} key", "kind": kind, **extra}
    response = await client.post(f"{API}/api-keys", headers=bearer(caller), json=body)
    assert response.status_code == 201, response.text
    return response.json()


def key_header(key: dict[str, Any], **extra: str) -> dict[str, str]:
    return {"X-Sahayak-Key": key["key"], **extra}


def chat_header(started: dict[str, Any], **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {started['token']}", **extra}


# ---- the limiter --------------------------------------------------------------------------


def test_the_limiter_counts_inside_a_window_and_forgets_after_it() -> None:
    clock = [100.0]
    limiter = RateLimiter(clock=lambda: clock[0])
    assert all(limiter.hit("k", limit=3, window=60).allowed for _ in range(3))
    blocked = limiter.hit("k", limit=3, window=60)
    assert not blocked.allowed and 1 <= blocked.retry_after <= 60
    assert limiter.hit("other", limit=3, window=60).allowed  # keys are separate

    clock[0] += 61
    assert limiter.hit("k", limit=3, window=60).allowed

    limiter.reset("k")
    assert limiter.check("k", limit=1, window=60).allowed
    assert (
        not RateLimiter(enabled=False).check("k", limit=0, window=60).remaining
    )  # nothing to count
    assert RateLimiter(enabled=False).hit("k", limit=0, window=60).allowed


# ---- signing in ---------------------------------------------------------------------------


async def test_repeated_wrong_passwords_lock_that_person_out_and_nobody_else(
    app: FastAPI, settings: Settings, client: httpx.AsyncClient, team: Store
) -> None:
    app.state.limiter = RateLimiter()
    settings.login_max_failures = 3

    async def attempt(email: str, password: str) -> httpx.Response:
        return await client.post(f"{API}/auth/login", json={"email": email, "password": password})

    for _ in range(3):
        assert (await attempt("agent@stylenest.in", "wrong password!")).status_code == 401
    locked = await attempt("agent@stylenest.in", PASSWORD)  # even the right one, for now
    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "login_locked"
    assert int(locked.headers["Retry-After"]) > 0

    # Someone else on the same machine is only held back by the larger per-address limit.
    assert (await attempt("viewer@stylenest.in", PASSWORD)).status_code == 200
    # And a wrong guess at an email that does not exist counts the same, so it tells nothing.
    for _ in range(3):
        assert (await attempt("nobody@stylenest.in", "wrong password!")).status_code == 401
    assert (await attempt("nobody@stylenest.in", "wrong password!")).status_code == 429


# ---- API keys -----------------------------------------------------------------------------


async def test_a_key_is_shown_once_listed_without_its_secret_and_revoked_for_good(
    client: httpx.AsyncClient, store: Store
) -> None:
    key = await make_key(client, store["admin"])
    assert key["key"].startswith("sk_") and key["prefix"] == key["key"][:11]

    listed = await client.get(f"{API}/api-keys", headers=bearer(store["admin"]))
    assert listed.status_code == 200
    assert key["key"] not in listed.text
    assert [k["id"] for k in listed.json()] == [key["id"]]

    started = await client.post(f"{PUBLIC}/conversations", headers=key_header(key), json={})
    assert started.status_code == 201

    revoked = await client.delete(f"{API}/api-keys/{key['id']}", headers=bearer(store["admin"]))
    assert revoked.status_code == 204
    after = await client.post(f"{PUBLIC}/conversations", headers=key_header(key), json={})
    assert after.status_code == 401 and after.json()["error"]["code"] == "invalid_api_key"
    # The chat it started stops working with it.
    chat = await client.get(
        f"{PUBLIC}/conversations/{started.json()['conversation_id']}",
        headers=chat_header(started.json()),
    )
    assert chat.status_code == 401


async def test_keys_are_for_admins_and_a_page_key_needs_its_pages(
    client: httpx.AsyncClient, store: Store
) -> None:
    for role in ("viewer", "agent"):
        denied = await client.get(f"{API}/api-keys", headers=bearer(store[role]))
        assert denied.status_code == 403

    for body in (
        {"name": "x", "kind": "publishable"},
        {"name": "x", "kind": "publishable", "allowed_origins": ["https://shop.example.com/cart"]},
        {"name": "x", "kind": "secret", "allowed_origins": [SHOP]},
    ):
        bad = await client.post(f"{API}/api-keys", headers=bearer(store["admin"]), json=body)
        assert bad.status_code == 422, body
    ok = await make_key(
        client, store["admin"], "publishable", allowed_origins=["HTTPS://Shop.Example.com/"]
    )
    assert ok["allowed_origins"] == [SHOP] and ok["key"].startswith("pk_")


# ---- the public chat ----------------------------------------------------------------------


async def test_the_public_chat_shows_words_and_never_the_agents_tools(
    client: httpx.AsyncClient, store: Store
) -> None:
    key = await make_key(client, store["admin"])
    started = (
        await client.post(
            f"{PUBLIC}/conversations",
            headers=key_header(key),
            json={"customer_email": AARAV_EMAIL.upper()},
        )
    ).json()
    token = chat_header(started)

    turn = await client.post(
        f"{PUBLIC}/conversations/{started['conversation_id']}/messages",
        headers=token,
        json={"text": "Where is my order SN-48213?"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["messages"] and all(m["role"] == "assistant" for m in body["messages"])
    assert "SN-48213" in body["messages"][-1]["text"]

    history = (
        await client.get(f"{PUBLIC}/conversations/{started['conversation_id']}", headers=token)
    ).json()
    assert [m["role"] for m in history["messages"]] == ["customer", "assistant"]
    for forbidden in ("tool_calls", "tool_call_id", "tool_name", "get_order", "provider"):
        assert forbidden not in json.dumps(history), forbidden


async def test_the_stream_only_carries_text_events(client: httpx.AsyncClient, store: Store) -> None:
    key = await make_key(client, store["admin"])
    started = (
        await client.post(
            f"{PUBLIC}/conversations", headers=key_header(key), json={"customer_email": AARAV_EMAIL}
        )
    ).json()
    async with client.stream(
        "POST",
        f"{PUBLIC}/conversations/{started['conversation_id']}/messages/stream",
        headers=chat_header(started),
        json={"text": "Where is my order SN-48213?"},
    ) as response:
        assert response.status_code == 200
        raw = "".join([piece async for piece in response.aiter_text()])
    events = [line[7:] for line in raw.splitlines() if line.startswith("event: ")]
    assert events[-1] == "done"
    assert set(events) <= {"token", "reset", "done"}, events
    assert "tool" not in raw


async def test_a_page_key_works_only_from_its_pages_and_a_chat_token_opens_only_its_chat(
    client: httpx.AsyncClient, store: Store
) -> None:
    key = await make_key(client, store["admin"], "publishable", allowed_origins=[SHOP])
    start = f"{PUBLIC}/conversations"

    assert (await client.post(start, headers=key_header(key), json={})).status_code == 403
    wrong = await client.post(
        start, headers=key_header(key, Origin="https://evil.example"), json={}
    )
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "origin_not_allowed"

    one = await client.post(start, headers=key_header(key, Origin=SHOP), json={})
    two = await client.post(start, headers=key_header(key, Origin=SHOP), json={})
    assert one.status_code == 201
    assert one.headers["access-control-allow-origin"] == SHOP
    first, second = one.json(), two.json()

    # Its own chat opens, the other's does not, and the answer does not reveal that it exists.
    own = await client.get(
        f"{PUBLIC}/conversations/{first['conversation_id']}",
        headers=chat_header(first, Origin=SHOP),
    )
    other = await client.get(
        f"{PUBLIC}/conversations/{second['conversation_id']}",
        headers=chat_header(first, Origin=SHOP),
    )
    assert own.status_code == 200 and other.status_code == 404

    # A page key may not claim to know who is chatting, and a chat token cannot start chats.
    claim = await client.post(
        start, headers=key_header(key, Origin=SHOP), json={"customer_email": AARAV_EMAIL}
    )
    assert claim.status_code == 403 and claim.json()["error"]["code"] == "secret_key_required"
    again = await client.post(start, headers=chat_header(first, Origin=SHOP), json={})
    assert again.status_code == 403

    # A chat token is not a sign-in token, and a sign-in token is not a chat token.
    console = await client.get(f"{API}/conversations", headers=chat_header(first))
    assert console.status_code == 401
    mine = await client.get(
        f"{PUBLIC}/conversations/{first['conversation_id']}", headers=bearer(store["admin"])
    )
    assert mine.status_code == 401


async def test_preflight_is_answered_for_any_page_and_the_console_list_is_untouched(
    client: httpx.AsyncClient,
) -> None:
    preflight = await client.options(
        f"{PUBLIC}/conversations",
        headers={"Origin": SHOP, "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == SHOP
    assert "x-sahayak-key" in preflight.headers["access-control-allow-headers"].lower()

    console = await client.options(
        f"{API}/conversations",
        headers={"Origin": SHOP, "Access-Control-Request-Method": "POST"},
    )
    assert console.status_code == 400  # the console's own list does not include this page


async def test_a_visitor_cannot_start_chats_or_send_messages_without_limit(
    app: FastAPI, settings: Settings, client: httpx.AsyncClient, store: Store
) -> None:
    app.state.limiter = RateLimiter()
    settings.public_conversations_per_ip_hour = 2
    settings.public_messages_per_conversation_minute = 1
    key = await make_key(client, store["admin"], "publishable", allowed_origins=[SHOP])
    headers = key_header(key, Origin=SHOP)

    chats = [
        await client.post(f"{PUBLIC}/conversations", headers=headers, json={}) for _ in range(3)
    ]
    assert [c.status_code for c in chats] == [201, 201, 429]
    assert int(chats[2].headers["Retry-After"]) > 0
    assert chats[2].headers["access-control-allow-origin"] == SHOP  # the page can read the error

    started = chats[0].json()
    url = f"{PUBLIC}/conversations/{started['conversation_id']}/messages"
    sent = [
        await client.post(url, headers=chat_header(started, Origin=SHOP), json={"text": "hi"})
        for _ in range(2)
    ]
    assert [s.status_code for s in sent] == [200, 429]


def test_a_chat_token_is_bound_to_one_chat_and_expires(settings: Settings) -> None:
    import uuid

    ids = {k: uuid.uuid4() for k in ("key_id", "workspace_id", "conversation_id")}
    token = read_chat_token(settings, create_chat_token(settings, now=utcnow(), **ids))
    assert (token.key_id, token.workspace_id, token.conversation_id) == tuple(ids.values())
    import pytest

    from sahayak.core.security import TokenExpired

    with pytest.raises(TokenExpired):
        read_chat_token(settings, create_chat_token(settings, now=NOW, **ids))


# ---- guessing at someone's orders ---------------------------------------------------------


async def test_wrong_guesses_at_an_orders_email_stop_the_lookups_and_hand_over(
    sessionmaker: async_sessionmaker[AsyncSession], store: Store
) -> None:
    async with tool_context(sessionmaker) as ctx:
        for _ in range(MAX_FAILED_LOOKUPS):
            result = json.loads(
                (
                    await execute(
                        ctx, call("get_order", order_number="SN-48213", contact="guess@example.com")
                    )
                ).content
            )
            assert result["found"] is False
        assert ctx.conversation.status is ConversationStatus.needs_human

        # Even the right email no longer opens the order in this conversation.
        right = json.loads(
            (
                await execute(ctx, call("get_order", order_number="SN-48213", contact=AARAV_EMAIL))
            ).content
        )
        assert right["found"] is False and right["locked"] is True
        assert "order" not in right
