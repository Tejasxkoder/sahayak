"""The short-lived pass that lets a browser open the voice socket.

A browser cannot put an Authorization header on a WebSocket, so the console first asks
``POST /voice/sessions`` (signed in as usual) and gets a pass that is good for one minute, for
one conversation. The key itself never leaves the server."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt

from sahayak.core.config import Settings
from sahayak.core.security import ALGORITHM, ISSUER, TokenError, TokenExpired

TICKET_TYPE = "voice"
TICKET_SECONDS = 60


@dataclass(frozen=True, slots=True)
class Ticket:
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID
    language: str


def create_ticket(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    language: str,
    now: datetime,
) -> str:
    payload = {
        "iss": ISSUER,
        "typ": TICKET_TYPE,
        "sub": str(user_id),
        "wid": str(workspace_id),
        "cid": str(conversation_id),
        "lang": language,
        "iat": now,
        "exp": now + timedelta(seconds=TICKET_SECONDS),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def read_ticket(settings: Settings, token: str) -> Ticket:
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "wid", "cid", "lang", "typ", "iss"]},
        )
        if payload["typ"] != TICKET_TYPE:
            raise TokenError("not a voice ticket")  # an access token must not open the socket
        return Ticket(
            user_id=uuid.UUID(payload["sub"]),
            workspace_id=uuid.UUID(payload["wid"]),
            conversation_id=uuid.UUID(payload["cid"]),
            language=payload["lang"],
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired("ticket expired") from exc
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise TokenError("malformed ticket") from exc
