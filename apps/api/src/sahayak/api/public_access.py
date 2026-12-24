"""Who is calling the public API: a key, or the chat token that a key handed out."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from sahayak.api.deps import LimiterDep, NowDep, SessionDep, SettingsDep
from sahayak.core.errors import Forbidden, NotFound, Unauthorized
from sahayak.core.security import TokenError, TokenExpired
from sahayak.models import ApiKey
from sahayak.services import api_keys as key_service
from sahayak.services.chat_token import read_chat_token

_bearer = HTTPBearer(auto_error=False, description="The chat token from POST /public/conversations")


@dataclass(frozen=True, slots=True)
class PublicAccess:
    workspace_id: uuid.UUID
    key: ApiKey
    conversation_id: uuid.UUID | None  # set when the caller holds a chat token for one chat

    def check_conversation(self, conversation_id: uuid.UUID) -> None:
        """A chat token opens its own chat. Any other is reported as missing, not as forbidden,
        so it says nothing about which conversations exist."""
        if self.conversation_id is not None and self.conversation_id != conversation_id:
            raise NotFound("Conversation not found", code="conversation_not_found")


async def get_public_access(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    now: NowDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    x_sahayak_key: Annotated[str | None, Header(description="Your API key")] = None,
) -> PublicAccess:
    origin = request.headers.get("origin")
    if origin:
        # Lets a browser read the answer, errors included. It is safe because an answer to a
        # page that may not use the key is only ever an error, and nothing here uses cookies.
        request.state.cors_origin = origin

    conversation_id: uuid.UUID | None = None
    if x_sahayak_key:
        key = await key_service.authenticate(session, x_sahayak_key.strip(), now)
        if key is None:
            raise Unauthorized("The API key is not valid", code="invalid_api_key")
    elif credentials is not None:
        try:
            token = read_chat_token(settings, credentials.credentials)
        except TokenExpired as exc:
            raise Unauthorized(
                "This chat has expired, start a new one", code="chat_expired"
            ) from exc
        except TokenError as exc:
            raise Unauthorized("The chat token is not valid", code="invalid_chat_token") from exc
        # A revoked key ends the chats it started.
        key = await key_service.get_active_key(session, token.key_id)
        if key is None or key.workspace_id != token.workspace_id:
            raise Unauthorized("The chat token is not valid", code="invalid_chat_token")
        conversation_id = token.conversation_id
    else:
        raise Unauthorized(
            "Send your API key as 'X-Sahayak-Key', or a chat token as 'Authorization: Bearer'",
            code="missing_credentials",
        )

    if not key_service.origin_allowed(key, origin):
        raise Forbidden("This key cannot be used from this page", code="origin_not_allowed")
    limiter.enforce(
        f"public:key:{key.id}",
        limit=settings.public_requests_per_key_minute,
        window=60,
        what="requests",
    )
    return PublicAccess(workspace_id=key.workspace_id, key=key, conversation_id=conversation_id)


PublicDep = Annotated[PublicAccess, Depends(get_public_access)]
