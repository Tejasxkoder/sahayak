"""Password hashing, access tokens and refresh token helpers."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.models.membership import Role

ISSUER = "sahayak"
ALGORITHM = "HS256"
ACCESS_TYPE = "access"
_REQUIRED_CLAIMS = ["exp", "iat", "sub", "wid", "role", "jti", "typ", "iss"]


class TokenError(Exception):
    """The access token is malformed or was not signed by us."""


class TokenExpired(TokenError):
    """The token is genuine but out of date, so a client should use its refresh token."""


class PasswordService:
    """Argon2id hashing. The work is CPU heavy, so it runs off the event loop."""

    def __init__(self, *, fast: bool = False) -> None:
        # ``fast`` is for tests only: real parameters would make the suite crawl.
        self._hasher = (
            PasswordHasher(time_cost=1, memory_cost=8, parallelism=1) if fast else PasswordHasher()
        )
        # Checked against when an email is unknown, so "no such user" and "wrong password"
        # cost the same and a caller cannot tell them apart by timing.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(16))

    async def hash(self, password: str) -> str:
        return await asyncio.to_thread(self._hasher.hash, password)

    async def verify(self, password: str, password_hash: str) -> bool:
        return await asyncio.to_thread(self._verify, password, password_hash)

    async def verify_dummy(self, password: str) -> None:
        await asyncio.to_thread(self._verify, password, self._dummy_hash)

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)

    def _verify(self, password: str, password_hash: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    role: Role
    token_id: str
    expires_at: datetime


def create_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    role: Role,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """Return a signed token and when it expires.

    The role is in the token for clients to read. The server never trusts it: every request
    looks the role up again, so changing someone's role takes effect at once.
    """
    issued_at = now or utcnow()
    expires_at = issued_at + timedelta(minutes=settings.access_token_minutes)
    payload = {
        "iss": ISSUER,
        "typ": ACCESS_TYPE,
        "sub": str(user_id),
        "wid": str(workspace_id),
        "role": role.value,
        "jti": uuid.uuid4().hex,
        "iat": issued_at,
        "exp": expires_at,
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM), expires_at


def decode_access_token(settings: Settings, token: str) -> AccessClaims:
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            options={"require": _REQUIRED_CLAIMS},
        )
        if payload["typ"] != ACCESS_TYPE:
            raise TokenError("not an access token")
        return AccessClaims(
            user_id=uuid.UUID(payload["sub"]),
            workspace_id=uuid.UUID(payload["wid"]),
            role=Role(payload["role"]),
            token_id=payload["jti"],
            expires_at=datetime.fromtimestamp(payload["exp"], tz=utcnow().tzinfo),
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired("token expired") from exc
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise TokenError("malformed token") from exc


def new_refresh_token() -> str:
    """An opaque random token. It carries no data, so only the database can vouch for it."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    """Refresh tokens are stored hashed, so a leaked database cannot be used to sign in."""
    return hashlib.sha256(token.encode()).hexdigest()
