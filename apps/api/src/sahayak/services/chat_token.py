"""The pass a visitor's browser holds for one chat.

The widget starts a chat with the publishable key and gets this back. From then on it can only
read and write that one conversation, so the key alone cannot be used to open someone else's.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt

from sahayak.core.config import Settings
from sahayak.core.security import ALGORITHM, ISSUER, TokenError, TokenExpired

CHAT_TOKEN_TYPE = "chat"


@dataclass(frozen=True, slots=True)
class ChatToken:
    key_id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID


def lifetime_seconds(settings: Settings) -> int:
    return settings.public_chat_token_hours * 3600


def create_chat_token(
    settings: Settings,
    *,
    key_id: uuid.UUID,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    now: datetime,
) -> str:
    payload = {
        "iss": ISSUER,
        "typ": CHAT_TOKEN_TYPE,
        "kid": str(key_id),
        "wid": str(workspace_id),
        "cid": str(conversation_id),
        "iat": now,
        "exp": now + timedelta(seconds=lifetime_seconds(settings)),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def read_chat_token(settings: Settings, token: str) -> ChatToken:
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "kid", "wid", "cid", "typ", "iss"]},
        )
        if payload["typ"] != CHAT_TOKEN_TYPE:
            raise TokenError("not a chat token")  # an access token must not open a chat
        return ChatToken(
            key_id=uuid.UUID(payload["kid"]),
            workspace_id=uuid.UUID(payload["wid"]),
            conversation_id=uuid.UUID(payload["cid"]),
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired("chat token expired") from exc
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise TokenError("malformed chat token") from exc
