"""Webhooks: signing, where they may be sent, sending with retries, and the refund events."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from chat_support import AARAV_EMAIL, say, start
from sahayak.core.config import Settings
from sahayak.core.errors import Unprocessable
from sahayak.models import DeliveryStatus, Workspace
from sahayak.services import webhooks as hooks
from support import API, NOW, bearer

Store = dict[str, dict[str, Any]]
URL = "http://shop.test/hooks/sahayak"


async def add_webhook(
    client: httpx.AsyncClient,
    caller: dict[str, Any],
    events: list[str] | None = None,
    url: str = URL,
) -> dict[str, Any]:
    body = {"url": url, "events": events or ["refund.approved"]}
    response = await client.post(f"{API}/webhooks", headers=bearer(caller), json=body)
    assert response.status_code == 201, response.text
    return response.json()


def store_that_answers(*statuses: int) -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    """A stand-in for the store's server: records what it gets and answers with these statuses,
    the last one for every request after."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(statuses[min(len(seen), len(statuses)) - 1])

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


async def queue_event(app: FastAPI, event: str = "refund.approved") -> None:
    async with app.state.sessionmaker() as session:
        workspace = await session.scalar(select(Workspace))
        assert workspace is not None
        await hooks.enqueue(session, workspace.id, event, {"order_number": "SN-1"}, NOW)
        await session.commit()


async def deliveries(
    client: httpx.AsyncClient, caller: dict[str, Any], hook: dict[str, Any]
) -> list[dict[str, Any]]:
    response = await client.get(f"{API}/webhooks/{hook['id']}/deliveries", headers=bearer(caller))
    assert response.status_code == 200, response.text
    return response.json()["items"]


# ---- signing ------------------------------------------------------------------------------


def test_the_signature_is_an_hmac_of_the_time_and_the_exact_body() -> None:
    body = b'{"a":1}'
    expected = hmac.new(b"whsec_x", b"1700000000." + body, hashlib.sha256).hexdigest()
    assert hooks.signature_header("whsec_x", 1_700_000_000, body) == f"t=1700000000,v1={expected}"
    assert hooks.sign("whsec_x", 1_700_000_001, body) != expected  # the time is part of it
    assert hooks.sign("whsec_y", 1_700_000_000, body) != expected


# ---- where a webhook may be sent ----------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example.com/hook",  # not https
        "https://user:secret@shop.example.com/hook",
        "https://127.0.0.1/hook",
        "https://[::1]/hook",
        "https://10.0.0.5/hook",
        "https://192.168.1.10/hook",
        "https://169.254.169.254/latest/meta-data",  # the cloud metadata service
        "https://[::ffff:127.0.0.1]/hook",
        "ftp://shop.example.com/hook",
        "https:///hook",
    ],
)
async def test_a_webhook_cannot_be_aimed_inside_the_network(url: str) -> None:
    with pytest.raises(Unprocessable):
        await hooks.resolve_target(url, allow_private=False)


async def test_a_public_address_is_pinned_so_it_cannot_change_after_the_check() -> None:
    target = await hooks.resolve_target("https://93.184.216.34:8443/a?b=1", allow_private=False)
    assert target.url == "https://93.184.216.34:8443/a?b=1"
    assert target.headers == {"Host": "93.184.216.34:8443"}
    assert target.extensions == {"sni_hostname": "93.184.216.34"}
    local = await hooks.resolve_target("http://localhost:9000/x", allow_private=True)
    assert local.url == "http://localhost:9000/x" and not local.headers


# ---- managing them ------------------------------------------------------------------------


async def test_a_webhook_is_made_with_a_secret_shown_once_and_managed_by_admins(
    settings: Settings, client: httpx.AsyncClient, store: Store
) -> None:
    refused = await client.post(
        f"{API}/webhooks",
        headers=bearer(store["admin"]),
        json={"url": "http://shop.example.com/h", "events": ["refund.approved"]},
    )
    assert (
        refused.status_code == 422 and refused.json()["error"]["code"] == "webhook_url_not_allowed"
    )

    settings.webhook_allow_private = True
    unknown = await client.post(
        f"{API}/webhooks", headers=bearer(store["admin"]), json={"url": URL, "events": ["x.y"]}
    )
    assert (
        unknown.status_code == 422 and unknown.json()["error"]["code"] == "webhook_events_invalid"
    )

    hook = await add_webhook(client, store["admin"], ["refund.rejected", "refund.approved"])
    assert hook["secret"].startswith("whsec_") and hook["events"] == [
        "refund.approved",
        "refund.rejected",
    ]
    listed = await client.get(f"{API}/webhooks", headers=bearer(store["admin"]))
    assert hook["secret"] not in listed.text and listed.json()[0]["id"] == hook["id"]

    for role in ("viewer", "agent"):
        denied = await client.get(f"{API}/webhooks", headers=bearer(store[role]))
        assert denied.status_code == 403

    off = await client.patch(
        f"{API}/webhooks/{hook['id']}", headers=bearer(store["admin"]), json={"is_active": False}
    )
    assert off.status_code == 200 and off.json()["is_active"] is False
    gone = await client.delete(f"{API}/webhooks/{hook['id']}", headers=bearer(store["admin"]))
    assert gone.status_code == 204
    again = await client.delete(f"{API}/webhooks/{hook['id']}", headers=bearer(store["admin"]))
    assert again.status_code == 404


# ---- sending ------------------------------------------------------------------------------


async def test_an_event_is_sent_signed_to_those_who_asked_for_it(
    app: FastAPI, settings: Settings, client: httpx.AsyncClient, store: Store
) -> None:
    settings.webhook_allow_private = True
    wants = await add_webhook(client, store["admin"], ["refund.approved"])
    other = await add_webhook(client, store["admin"], ["refund.rejected"])
    await queue_event(app)

    http, seen = store_that_answers(200)
    tried = await hooks.process_due(app.state.sessionmaker, http, settings, NOW)
    assert tried == 1 and len(seen) == 1

    request = seen[0]
    body = request.content
    timestamp = int(NOW.timestamp())
    assert request.headers["sahayak-signature"] == hooks.signature_header(
        wants["secret"], timestamp, body
    )
    assert request.headers["sahayak-event"] == "refund.approved"
    assert str(request.url) == URL
    event = json.loads(body)
    assert event["type"] == "refund.approved" and event["data"] == {"order_number": "SN-1"}

    (delivery,) = await deliveries(client, store["admin"], wants)
    assert delivery["status"] == "delivered" and delivery["attempts"] == 1
    assert await deliveries(client, store["admin"], other) == []

    again = await hooks.process_due(app.state.sessionmaker, http, settings, NOW)
    assert again == 0  # delivered once is delivered once


async def test_a_failing_receiver_is_tried_again_later_and_then_given_up_on(
    app: FastAPI, settings: Settings, client: httpx.AsyncClient, store: Store
) -> None:
    settings.webhook_allow_private = True
    settings.webhook_max_attempts = 3
    hook = await add_webhook(client, store["admin"])
    await queue_event(app)
    http, seen = store_that_answers(500)
    sm = app.state.sessionmaker

    assert await hooks.process_due(sm, http, settings, NOW) == 1
    (delivery,) = await deliveries(client, store["admin"], hook)
    assert (delivery["status"], delivery["attempts"], delivery["response_status"]) == (
        "pending",
        1,
        500,
    )
    assert delivery["next_attempt_at"].startswith("2026-12-14T10:00:30")  # 30 seconds later

    assert await hooks.process_due(sm, http, settings, NOW + timedelta(seconds=10)) == 0  # not yet
    assert await hooks.process_due(sm, http, settings, NOW + timedelta(seconds=31)) == 1
    assert await hooks.process_due(sm, http, settings, NOW + timedelta(hours=1)) == 1
    (delivery,) = await deliveries(client, store["admin"], hook)
    assert delivery["status"] == DeliveryStatus.failed and delivery["attempts"] == 3
    assert delivery["next_attempt_at"] is None and len(seen) == 3

    assert await hooks.process_due(sm, http, settings, NOW + timedelta(days=2)) == 0


async def test_the_test_button_sends_a_ping_once_and_shows_the_answer(
    app: FastAPI, settings: Settings, client: httpx.AsyncClient, store: Store
) -> None:
    settings.webhook_allow_private = True
    hook = await add_webhook(client, store["admin"])
    app.state.http, seen = store_that_answers(503)

    result = await client.post(f"{API}/webhooks/{hook['id']}/test", headers=bearer(store["admin"]))
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["event_type"] == "ping" and body["response_status"] == 503
    assert body["status"] == "failed" and body["next_attempt_at"] is None  # no retries for a test
    assert len(seen) == 1


async def test_a_refund_asked_for_and_then_approved_is_reported_to_the_store(
    app: FastAPI, settings: Settings, client: httpx.AsyncClient, store: Store
) -> None:
    settings.webhook_allow_private = True
    hook = await add_webhook(
        client, store["admin"], ["refund.requested", "refund.approved", "refund.rejected"]
    )

    conversation = await start(client, store["agent"])
    ask = f"I want to return order SN-48213, my email is {AARAV_EMAIL}"
    await say(client, store["agent"], conversation["id"], ask)
    await say(client, store["agent"], conversation["id"], "yes please")  # ₹2,499: needs a person

    (requested,) = await deliveries(client, store["admin"], hook)
    data = requested["payload"]["data"]
    assert requested["event_type"] == "refund.requested"
    assert (data["order_number"], data["amount_minor"], data["status"]) == (
        "SN-48213",
        249_900,
        "pending_approval",
    )
    assert data["currency"] == "INR" and data["auto_approved"] is False

    approved = await client.post(
        f"{API}/refunds/{data['refund_id']}/approve", headers=bearer(store["agent"])
    )
    assert approved.status_code == 200, approved.text
    events = {d["event_type"]: d for d in await deliveries(client, store["admin"], hook)}
    assert set(events) == {"refund.requested", "refund.approved"}
    decided = events["refund.approved"]["payload"]["data"]
    assert decided["refund_id"] == data["refund_id"] and decided["status"] == "approved"
    assert decided["decided_by"] == "Team Member"
