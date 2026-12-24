from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Request, Response, status

from sahayak.api.deps import AdminDep, NowDep, SessionDep, SettingsDep
from sahayak.schemas.page import Page
from sahayak.schemas.webhooks import (
    DeliveryOut,
    WebhookCreate,
    WebhookCreated,
    WebhookOut,
    WebhookUpdate,
)
from sahayak.services import webhooks as webhook_service

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.get("", response_model=list[WebhookOut], summary="The workspace's webhooks (admin)")
async def list_webhooks(principal: AdminDep, session: SessionDep) -> list[WebhookOut]:
    rows = await webhook_service.list_endpoints(session, principal.workspace_id)
    return [WebhookOut.of(r) for r in rows]


@router.post(
    "",
    response_model=WebhookCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Add a webhook. The signing secret is in the answer once (admin)",
)
async def create_webhook(
    body: WebhookCreate, principal: AdminDep, session: SessionDep, settings: SettingsDep
) -> WebhookCreated:
    endpoint, secret = await webhook_service.create_endpoint(
        session, settings, principal.workspace_id, principal.actor, url=body.url, events=body.events
    )
    return WebhookCreated(**WebhookOut.of(endpoint).model_dump(), secret=secret)


@router.patch("/{webhook_id}", response_model=WebhookOut, summary="Change a webhook (admin)")
async def update_webhook(
    webhook_id: uuid.UUID,
    body: WebhookUpdate,
    principal: AdminDep,
    session: SessionDep,
    settings: SettingsDep,
) -> WebhookOut:
    endpoint = await webhook_service.update_endpoint(
        session,
        settings,
        principal.workspace_id,
        webhook_id,
        principal.actor,
        url=body.url,
        events=body.events,
        is_active=body.is_active,
    )
    return WebhookOut.of(endpoint)


@router.delete(
    "/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove a webhook (admin)"
)
async def delete_webhook(
    webhook_id: uuid.UUID, principal: AdminDep, session: SessionDep
) -> Response:
    await webhook_service.delete_endpoint(
        session, principal.workspace_id, webhook_id, principal.actor
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{webhook_id}/test",
    response_model=DeliveryOut,
    summary="Send a test event right now and show what the store answered (admin)",
)
async def test_webhook(
    webhook_id: uuid.UUID,
    request: Request,
    principal: AdminDep,
    session: SessionDep,
    settings: SettingsDep,
    now: NowDep,
) -> DeliveryOut:
    endpoint = await webhook_service.get_endpoint(session, principal.workspace_id, webhook_id)
    delivery = await webhook_service.send_test(
        session, request.app.state.http, settings, endpoint, now
    )
    return DeliveryOut.of(delivery)


@router.get(
    "/{webhook_id}/deliveries",
    response_model=Page[DeliveryOut],
    summary="What was sent to this webhook and how it went, newest first (admin)",
)
async def list_deliveries(
    webhook_id: uuid.UUID,
    principal: AdminDep,
    session: SessionDep,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[DeliveryOut]:
    await webhook_service.get_endpoint(session, principal.workspace_id, webhook_id)
    rows, total = await webhook_service.list_deliveries(
        session, principal.workspace_id, webhook_id, limit=limit, offset=offset
    )
    return Page(items=[DeliveryOut.of(r) for r in rows], total=total, limit=limit, offset=offset)
