"""Webhooks: telling the store's own systems when something happens, such as a refund decision.

An event is written to ``webhook_deliveries`` in the same transaction as the change it reports.
A worker then sends it, signed, and tries again with growing pauses until the store answers 2xx
or the tries run out. Nothing is lost when the server restarts, and nothing is sent for a change
that was rolled back.

Each request carries ``Sahayak-Signature: t=<unix seconds>,v1=<hex>``, where the hex is an
HMAC-SHA256 of ``"<t>.<body>"`` with the endpoint's secret. The receiver recomputes it and
should refuse a timestamp more than a few minutes old.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.errors import NotFound, Unprocessable
from sahayak.models import DeliveryStatus, Refund, RefundStatus, WebhookDelivery, WebhookEndpoint
from sahayak.services import audit
from sahayak.services.audit import Actor

log = logging.getLogger("sahayak.webhooks")

EVENT_TYPES = ("refund.requested", "refund.approved", "refund.rejected")
PING = "ping"  # only sent by the "send a test" button, never subscribed to
BACKOFF_SECONDS = (30, 300, 1800, 7200, 43200)  # after the 1st, 2nd, ... failed try
LEASE_SECONDS = 120  # how long one worker owns a delivery it picked up
TIMEOUT_SECONDS = 10.0
SIGNATURE_HEADER = "Sahayak-Signature"


# ---- signing ------------------------------------------------------------------------------


def new_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"


def sign(secret: str, timestamp: int, body: bytes) -> str:
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signature_header(secret: str, timestamp: int, body: bytes) -> str:
    return f"t={timestamp},v1={sign(secret, timestamp, body)}"


def serialize(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()


# ---- where a webhook may be sent ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Target:
    """What to actually connect to. For a public host this is its checked IP address, with the
    name kept for the Host header and the certificate, so the address cannot change between the
    check and the connection."""

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)


def _refuse(message: str, code: str = "webhook_url_not_allowed") -> Unprocessable:
    return Unprocessable(message, code=code)


async def resolve_target(url: str, *, allow_private: bool) -> Target:
    """Check that ``url`` points at the public internet and say how to reach it.

    A webhook is a request the server makes to an address someone else chose. Without this
    check it could be aimed at the cloud metadata service or at databases inside the network.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _refuse("The URL must start with https:// and name a host")
    if parts.username or parts.password:
        raise _refuse("The URL must not contain a user name or password")
    if allow_private:  # development only
        return Target(url)
    if parts.scheme != "https":
        raise _refuse("The URL must use https")

    host = parts.hostname
    port = parts.port or 443
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise _refuse(f"The host {host} could not be found", "webhook_host_unknown") from exc
    addresses: list[str] = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise _refuse("The URL points inside a private network, which is not allowed")
        addresses.append(str(ip))
    address = addresses[0]
    netloc = f"[{address}]" if ":" in address else address
    if parts.port:
        netloc += f":{parts.port}"
    host_header = host if not parts.port else f"{host}:{parts.port}"
    return Target(
        url=urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, "")),
        headers={"Host": host_header},
        extensions={"sni_hostname": host},
    )


# ---- endpoints (what the console manages) -------------------------------------------------


def _check_events(events: list[str]) -> list[str]:
    unknown = sorted(set(events) - set(EVENT_TYPES))
    if unknown or not events:
        raise Unprocessable(
            f"Choose from: {', '.join(EVENT_TYPES)}",
            code="webhook_events_invalid",
            details={"unknown": unknown},
        )
    return sorted(set(events))


async def create_endpoint(
    session: AsyncSession,
    settings: Settings,
    workspace_id: uuid.UUID,
    actor: Actor,
    *,
    url: str,
    events: list[str],
) -> tuple[WebhookEndpoint, str]:
    """Returns the endpoint and its secret, which is shown only now."""
    url = url.strip()
    await resolve_target(url, allow_private=settings.webhook_allow_private)
    endpoint = WebhookEndpoint(
        workspace_id=workspace_id,
        url=url,
        secret=new_secret(),
        events=_check_events(events),
        created_by=actor.label[:160],
    )
    session.add(endpoint)
    await session.flush()
    audit.record(
        session,
        workspace_id,
        actor,
        "webhook.created",
        f"{actor.label} added the webhook {url}",
        target_type="webhook",
        target_id=endpoint.id,
        details={"url": url, "events": endpoint.events},
    )
    await session.commit()
    return endpoint, endpoint.secret


async def get_endpoint(
    session: AsyncSession, workspace_id: uuid.UUID, endpoint_id: uuid.UUID
) -> WebhookEndpoint:
    endpoint = await session.scalar(
        select(WebhookEndpoint).where(
            WebhookEndpoint.workspace_id == workspace_id, WebhookEndpoint.id == endpoint_id
        )
    )
    if endpoint is None:
        raise NotFound("Webhook not found", code="webhook_not_found")
    return endpoint


async def list_endpoints(session: AsyncSession, workspace_id: uuid.UUID) -> list[WebhookEndpoint]:
    rows = await session.scalars(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.workspace_id == workspace_id)
        .order_by(WebhookEndpoint.created_at.desc())
    )
    return list(rows)


async def update_endpoint(
    session: AsyncSession,
    settings: Settings,
    workspace_id: uuid.UUID,
    endpoint_id: uuid.UUID,
    actor: Actor,
    *,
    url: str | None,
    events: list[str] | None,
    is_active: bool | None,
) -> WebhookEndpoint:
    endpoint = await get_endpoint(session, workspace_id, endpoint_id)
    changes: dict[str, Any] = {}
    if url is not None and url.strip() != endpoint.url:
        await resolve_target(url.strip(), allow_private=settings.webhook_allow_private)
        endpoint.url = changes["url"] = url.strip()
    if events is not None:
        endpoint.events = changes["events"] = _check_events(events)
    if is_active is not None and is_active != endpoint.is_active:
        endpoint.is_active = changes["is_active"] = is_active
    if changes:
        audit.record(
            session,
            workspace_id,
            actor,
            "webhook.updated",
            f"{actor.label} changed the webhook {endpoint.url}",
            target_type="webhook",
            target_id=endpoint.id,
            details=changes,
        )
        await session.commit()
    return endpoint


async def delete_endpoint(
    session: AsyncSession, workspace_id: uuid.UUID, endpoint_id: uuid.UUID, actor: Actor
) -> None:
    endpoint = await get_endpoint(session, workspace_id, endpoint_id)
    audit.record(
        session,
        workspace_id,
        actor,
        "webhook.deleted",
        f"{actor.label} removed the webhook {endpoint.url}",
        target_type="webhook",
        target_id=endpoint.id,
        details={"url": endpoint.url},
    )
    await session.delete(endpoint)
    await session.commit()


async def list_deliveries(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    endpoint_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
) -> tuple[list[WebhookDelivery], int]:
    where = (
        WebhookDelivery.workspace_id == workspace_id,
        WebhookDelivery.endpoint_id == endpoint_id,
    )
    total = await session.scalar(select(func.count()).select_from(WebhookDelivery).where(*where))
    rows = await session.scalars(
        select(WebhookDelivery)
        .where(*where)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total or 0


# ---- events (what the rest of the code reports) -------------------------------------------


def _envelope(
    event_type: str, workspace_id: uuid.UUID, data: dict[str, Any], now: datetime
) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "type": event_type,
        "created_at": now.isoformat(),
        "workspace_id": str(workspace_id),
        "data": data,
    }


async def enqueue(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    event_type: str,
    data: dict[str, Any],
    now: datetime,
) -> int:
    """Queue the event for every active endpoint that wants it. Added to the caller's session,
    not committed: it is saved or lost together with the change it reports."""
    endpoints = await session.scalars(
        select(WebhookEndpoint).where(
            WebhookEndpoint.workspace_id == workspace_id, WebhookEndpoint.is_active.is_(True)
        )
    )
    queued = 0
    for endpoint in endpoints:
        if event_type in endpoint.events:
            session.add(
                WebhookDelivery(
                    workspace_id=workspace_id,
                    endpoint_id=endpoint.id,
                    event_type=event_type,
                    payload=_envelope(event_type, workspace_id, data, now),
                    next_attempt_at=now,
                )
            )
            queued += 1
    return queued


def refund_event_data(
    refund: Refund, *, order_number: str, item: str, currency: str, auto_approved: bool = False
) -> dict[str, Any]:
    """What a refund event tells the store. ``status`` is approved, rejected or pending_approval
    (an approved refund is stored as processed, which is its own detail)."""
    status = "approved" if refund.status is RefundStatus.processed else refund.status.value
    return {
        "refund_id": str(refund.id),
        "order_number": order_number,
        "item": item,
        "amount_minor": refund.amount_minor,
        "currency": currency,
        "status": status,
        "reason": refund.reason,
        "auto_approved": auto_approved,
        "decided_by": refund.decided_by,
        "decision_note": refund.decision_note,
        "conversation_id": str(refund.conversation_id) if refund.conversation_id else None,
    }


# ---- sending ------------------------------------------------------------------------------


async def attempt(
    http: httpx.AsyncClient,
    settings: Settings,
    endpoint: WebhookEndpoint,
    delivery: WebhookDelivery,
    now: datetime,
) -> tuple[bool, int | None, str | None]:
    """One try. Returns whether the store said 2xx, its status code, and what went wrong."""
    body = serialize(delivery.payload)
    try:
        target = await resolve_target(endpoint.url, allow_private=settings.webhook_allow_private)
        response = await http.post(
            target.url,
            content=body,
            headers={
                **target.headers,
                "Content-Type": "application/json",
                "User-Agent": "Sahayak-Webhooks/1.0",
                "Sahayak-Event": delivery.event_type,
                "Sahayak-Delivery": str(delivery.id),
                SIGNATURE_HEADER: signature_header(endpoint.secret, int(now.timestamp()), body),
            },
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,  # a redirect could lead somewhere the check did not cover
            extensions=target.extensions,
        )
    except Unprocessable as error:
        return False, None, error.message[:300]
    except httpx.HTTPError as error:
        return False, None, f"{type(error).__name__}: {error}"[:300]
    if 200 <= response.status_code < 300:
        return True, response.status_code, None
    return False, response.status_code, f"The store answered HTTP {response.status_code}"


def _record(
    delivery: WebhookDelivery,
    settings: Settings,
    now: datetime,
    result: tuple[bool, int | None, str | None],
    *,
    retry: bool = True,
) -> None:
    ok, code, error = result
    delivery.attempts += 1
    delivery.response_status = code
    delivery.last_error = error
    if ok:
        delivery.status = DeliveryStatus.delivered
        delivery.delivered_at = now
        delivery.next_attempt_at = None
    elif retry and delivery.attempts < settings.webhook_max_attempts:
        pause = BACKOFF_SECONDS[min(delivery.attempts, len(BACKOFF_SECONDS)) - 1]
        delivery.next_attempt_at = now + timedelta(seconds=pause)
    else:
        delivery.status = DeliveryStatus.failed
        delivery.next_attempt_at = None


async def send_test(
    session: AsyncSession,
    http: httpx.AsyncClient,
    settings: Settings,
    endpoint: WebhookEndpoint,
    now: datetime,
) -> WebhookDelivery:
    """Send a ``ping`` right now, once, so the person sees whether their receiver works."""
    delivery = WebhookDelivery(
        workspace_id=endpoint.workspace_id,
        endpoint_id=endpoint.id,
        event_type=PING,
        payload=_envelope(
            PING, endpoint.workspace_id, {"message": "This is a test from Sahayak."}, now
        ),
    )
    session.add(delivery)
    await session.flush()
    _record(
        delivery, settings, now, await attempt(http, settings, endpoint, delivery, now), retry=False
    )
    await session.commit()
    return delivery


async def _deliver_one(
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    delivery_id: uuid.UUID,
    now: datetime,
) -> bool:
    async with sessionmaker() as session:
        # Taking the delivery is one UPDATE that only one worker can win, so two server processes
        # never send the same event. If this one dies, the lease runs out and it is picked up again.
        claim = await session.execute(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.status == DeliveryStatus.pending,
                WebhookDelivery.next_attempt_at <= now,
            )
            .values(next_attempt_at=now + timedelta(seconds=LEASE_SECONDS))
        )
        await session.commit()
        if claim.rowcount != 1:  # type: ignore[attr-defined]
            return False
        delivery = await session.get(WebhookDelivery, delivery_id)
        assert delivery is not None
        endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id)
        if endpoint is None or not endpoint.is_active:
            delivery.status = DeliveryStatus.failed
            delivery.next_attempt_at = None
            delivery.last_error = "The webhook was turned off or removed"
        else:
            _record(delivery, settings, now, await attempt(http, settings, endpoint, delivery, now))
        await session.commit()
        return True


async def process_due(
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    now: datetime,
    *,
    limit: int = 20,
) -> int:
    """Send what is due. Returns how many were tried."""
    async with sessionmaker() as session:
        ids = list(
            await session.scalars(
                select(WebhookDelivery.id)
                .where(
                    WebhookDelivery.status == DeliveryStatus.pending,
                    WebhookDelivery.next_attempt_at <= now,
                )
                .order_by(WebhookDelivery.next_attempt_at)
                .limit(limit)
            )
        )
    tried = 0
    for delivery_id in ids:
        if await _deliver_one(sessionmaker, http, settings, delivery_id, now):
            tried += 1
    return tried


async def run_worker(
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        tried = 0
        try:
            tried = await process_due(sessionmaker, http, settings, utcnow())
        except Exception:
            log.exception("webhook worker failed, will try again")
        if not tried:  # keep going straight away while there is a backlog
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.webhook_poll_seconds)
