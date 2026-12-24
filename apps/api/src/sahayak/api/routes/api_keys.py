from __future__ import annotations

import uuid

from fastapi import APIRouter, Response, status

from sahayak.api.deps import AdminDep, NowDep, SessionDep
from sahayak.schemas.api_keys import ApiKeyCreate, ApiKeyCreated, ApiKeyOut
from sahayak.services import api_keys as key_service

router = APIRouter(prefix="/api-keys", tags=["api keys"])


@router.get("", response_model=list[ApiKeyOut], summary="The workspace's API keys (admin)")
async def list_api_keys(principal: AdminDep, session: SessionDep) -> list[ApiKeyOut]:
    return [ApiKeyOut.of(k) for k in await key_service.list_keys(session, principal.workspace_id)]


@router.post(
    "",
    response_model=ApiKeyCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Make an API key. The key is in the answer once and never again (admin)",
)
async def create_api_key(
    body: ApiKeyCreate, principal: AdminDep, session: SessionDep
) -> ApiKeyCreated:
    key, raw = await key_service.create_key(
        session,
        principal.workspace_id,
        principal.actor,
        name=body.name,
        kind=body.kind,
        allowed_origins=body.allowed_origins,
    )
    return ApiKeyCreated(**ApiKeyOut.of(key).model_dump(), key=raw)


@router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a key. It stops working at once (admin)",
)
async def revoke_api_key(
    key_id: uuid.UUID, principal: AdminDep, session: SessionDep, now: NowDep
) -> Response:
    await key_service.revoke_key(session, principal.workspace_id, key_id, principal.actor, now)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
