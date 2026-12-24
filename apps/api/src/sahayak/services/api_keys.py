"""API keys for the public API: make them, find them again from the key a caller sends, revoke."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import NotFound
from sahayak.models import ApiKey, KeyKind
from sahayak.services import audit
from sahayak.services.audit import Actor

KEY_PREFIX = {KeyKind.publishable: "pk", KeyKind.secret: "sk"}
# "pk_" or "sk_", eight hex characters that name the key, then the secret part.
KEY_RE = re.compile(r"^(pk|sk)_[0-9a-f]{8}[A-Za-z0-9_-]{20,64}$")
PREFIX_LENGTH = 11
LAST_USED_EVERY = timedelta(minutes=1)  # so a busy key does not write to the database per request


def hash_key(raw: str) -> str:
    # The key is 24 random bytes, so there is nothing to guess and a plain fast hash is enough.
    return hashlib.sha256(raw.encode()).hexdigest()


def new_key(kind: KeyKind) -> str:
    return f"{KEY_PREFIX[kind]}_{secrets.token_hex(4)}{secrets.token_urlsafe(24)}"


async def create_key(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    actor: Actor,
    *,
    name: str,
    kind: KeyKind,
    allowed_origins: list[str],
) -> tuple[ApiKey, str]:
    """Returns the row and the key itself, which is not stored and cannot be shown again."""
    raw = new_key(kind)
    key = ApiKey(
        workspace_id=workspace_id,
        name=name,
        kind=kind,
        prefix=raw[:PREFIX_LENGTH],
        key_hash=hash_key(raw),
        allowed_origins=allowed_origins if kind is KeyKind.publishable else [],
        created_by=actor.label[:160],
    )
    session.add(key)
    await session.flush()
    audit.record(
        session,
        workspace_id,
        actor,
        "api_key.created",
        f"{actor.label} made the {kind.value} API key {name!r}",
        target_type="api_key",
        target_id=key.id,
        details={"kind": kind.value, "prefix": key.prefix, "origins": key.allowed_origins},
    )
    await session.commit()
    return key, raw


async def list_keys(session: AsyncSession, workspace_id: uuid.UUID) -> list[ApiKey]:
    rows = await session.scalars(
        select(ApiKey).where(ApiKey.workspace_id == workspace_id).order_by(ApiKey.created_at.desc())
    )
    return list(rows)


async def revoke_key(
    session: AsyncSession, workspace_id: uuid.UUID, key_id: uuid.UUID, actor: Actor, now: datetime
) -> None:
    key = await session.scalar(
        select(ApiKey).where(ApiKey.workspace_id == workspace_id, ApiKey.id == key_id)
    )
    if key is None:
        raise NotFound("API key not found", code="api_key_not_found")
    if key.revoked_at is not None:
        return  # revoking twice is fine
    key.revoked_at = now
    audit.record(
        session,
        workspace_id,
        actor,
        "api_key.revoked",
        f"{actor.label} revoked the API key {key.name!r}",
        target_type="api_key",
        target_id=key.id,
        details={"prefix": key.prefix},
    )
    await session.commit()


async def authenticate(session: AsyncSession, raw: str, now: datetime) -> ApiKey | None:
    """The key this string belongs to, or None. A revoked key is the same as an unknown one."""
    if not KEY_RE.fullmatch(raw):
        return None
    key = await session.scalar(select(ApiKey).where(ApiKey.prefix == raw[:PREFIX_LENGTH]))
    if key is None or key.revoked_at is not None:
        return None
    if not hmac.compare_digest(key.key_hash, hash_key(raw)):
        return None
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_EVERY:
        key.last_used_at = now
        await session.commit()
    return key


async def get_active_key(session: AsyncSession, key_id: uuid.UUID) -> ApiKey | None:
    key = await session.get(ApiKey, key_id)
    return key if key is not None and key.revoked_at is None else None


def origin_allowed(key: ApiKey, origin: str | None) -> bool:
    """A secret key is not tied to a page. A publishable one works only from the pages listed."""
    if key.kind is KeyKind.secret:
        return True
    return origin is not None and origin.lower() in key.allowed_origins
