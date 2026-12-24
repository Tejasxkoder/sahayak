"""Sign-up, sign-in, refresh token rotation, sign-out and password changes.

Services own the transaction: each public function commits once at the end, or raises and
leaves the request's session to roll back.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.errors import AppError, Conflict, Forbidden, Unauthorized
from sahayak.core.security import (
    PasswordService,
    create_access_token,
    hash_refresh_token,
    new_refresh_token,
)
from sahayak.models import ActorType, Membership, RefreshToken, Role, User, Workspace
from sahayak.services import audit
from sahayak.services.audit import Actor


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    refresh_token: str
    expires_in: int
    user: User
    workspace: Workspace
    role: Role


def slugify(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:40].strip("-")
    return slug or "workspace"


async def _unique_slug(session: AsyncSession, name: str) -> str:
    base = slugify(name)
    candidate = base
    while await session.scalar(select(Workspace.id).where(Workspace.slug == candidate)):
        candidate = f"{base}-{secrets.token_hex(2)}"
    return candidate


def _invalid_credentials() -> Unauthorized:
    # One message for "no such email" and "wrong password", so the API does not reveal which.
    return Unauthorized("Incorrect email or password", code="invalid_credentials")


def _invalid_refresh_token() -> Unauthorized:
    return Unauthorized("Refresh token is invalid, expired or already used", code="invalid_refresh")


async def _store_refresh_token(
    session: AsyncSession,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    family_id: uuid.UUID,
    user_agent: str | None,
) -> tuple[str, RefreshToken]:
    raw = new_refresh_token()
    row = RefreshToken(
        user_id=user_id,
        workspace_id=workspace_id,
        family_id=family_id,
        token_hash=hash_refresh_token(raw),
        expires_at=utcnow() + timedelta(days=settings.refresh_token_days),
        user_agent=user_agent[:255] if user_agent else None,
    )
    session.add(row)
    await session.flush()
    return raw, row


def _tokens(
    settings: Settings, user: User, workspace: Workspace, role: Role, refresh_token: str
) -> IssuedTokens:
    access_token, _ = create_access_token(
        settings, user_id=user.id, workspace_id=workspace.id, role=role
    )
    return IssuedTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_minutes * 60,
        user=user,
        workspace=workspace,
        role=role,
    )


async def _revoke_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


async def register(
    session: AsyncSession,
    settings: Settings,
    passwords: PasswordService,
    *,
    workspace_name: str,
    full_name: str,
    email: str,
    password: str,
    user_agent: str | None,
) -> IssuedTokens:
    """Create a workspace and its first user, who becomes the owner."""
    if await session.scalar(select(User.id).where(User.email == email)):
        raise Conflict("An account with this email already exists", code="email_taken")

    workspace = Workspace(name=workspace_name, slug=await _unique_slug(session, workspace_name))
    user = User(email=email, full_name=full_name, password_hash=await passwords.hash(password))
    user.last_login_at = utcnow()
    session.add_all([workspace, user])
    await session.flush()
    session.add(Membership(workspace_id=workspace.id, user_id=user.id, role=Role.owner))
    audit.record(
        session,
        workspace.id,
        Actor(ActorType.user, str(user.id), full_name, Role.owner),
        "workspace.created",
        f"{full_name} created the workspace {workspace.name}",
        target_type="workspace",
        target_id=workspace.id,
        details={"slug": workspace.slug},
    )
    raw, _ = await _store_refresh_token(
        session,
        settings,
        user_id=user.id,
        workspace_id=workspace.id,
        family_id=uuid.uuid4(),
        user_agent=user_agent,
    )
    issued = _tokens(settings, user, workspace, Role.owner, raw)
    try:
        await session.commit()
    except IntegrityError as exc:  # two sign-ups with the same email at the same moment
        await session.rollback()
        raise Conflict("An account with this email already exists", code="email_taken") from exc
    return issued


async def login(
    session: AsyncSession,
    settings: Settings,
    passwords: PasswordService,
    *,
    email: str,
    password: str,
    workspace_slug: str | None,
    user_agent: str | None,
) -> IssuedTokens:
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        await passwords.verify_dummy(password)
        raise _invalid_credentials()
    if not await passwords.verify(password, user.password_hash) or not user.is_active:
        raise _invalid_credentials()

    query = (
        select(Membership, Workspace)
        .join(Workspace, Workspace.id == Membership.workspace_id)
        .where(Membership.user_id == user.id)
        .order_by(Membership.created_at, Membership.id)
    )
    if workspace_slug:
        query = query.where(Workspace.slug == workspace_slug)
    row = (await session.execute(query)).first()
    if row is None:
        raise Forbidden("This account has no access to that workspace", code="no_workspace")
    membership, workspace = row

    if passwords.needs_rehash(user.password_hash):  # hashing parameters were raised since sign-up
        user.password_hash = await passwords.hash(password)
    user.last_login_at = utcnow()
    raw, _ = await _store_refresh_token(
        session,
        settings,
        user_id=user.id,
        workspace_id=workspace.id,
        family_id=uuid.uuid4(),
        user_agent=user_agent,
    )
    issued = _tokens(settings, user, workspace, membership.role, raw)
    await session.commit()
    return issued


async def refresh(
    session: AsyncSession,
    settings: Settings,
    *,
    refresh_token: str,
    user_agent: str | None,
) -> IssuedTokens:
    """Swap a refresh token for a new pair. Every refresh token works exactly once.

    Presenting one that was already swapped means it was copied, so every token that came from
    the same sign-in is revoked and the real owner has to sign in again.
    """
    row = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(refresh_token))
    )
    if row is None:
        raise _invalid_refresh_token()

    family_id, token_id = row.family_id, row.id
    if row.revoked_at is not None:
        if row.replaced_by_id is not None:
            await _revoke_family(session, family_id)
            await session.commit()
        raise _invalid_refresh_token()
    if row.expires_at <= utcnow():
        raise _invalid_refresh_token()

    found = (
        await session.execute(
            select(User, Workspace, Membership)
            .join(Membership, Membership.user_id == User.id)
            .join(Workspace, Workspace.id == Membership.workspace_id)
            .where(User.id == row.user_id, Workspace.id == row.workspace_id)
        )
    ).first()
    if found is None or not found[0].is_active:
        await _revoke_family(session, family_id)
        await session.commit()
        raise _invalid_refresh_token()
    user, workspace, membership = found

    raw, replacement = await _store_refresh_token(
        session,
        settings,
        user_id=user.id,
        workspace_id=workspace.id,
        family_id=family_id,
        user_agent=user_agent,
    )
    # Only one of two simultaneous refreshes can flip this row, so a token cannot be used twice.
    swapped = await session.execute(
        update(RefreshToken)
        .where(RefreshToken.id == token_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow(), replaced_by_id=replacement.id)
    )
    if swapped.rowcount != 1:  # type: ignore[attr-defined]
        await session.rollback()
        await _revoke_family(session, family_id)
        await session.commit()
        raise _invalid_refresh_token()

    issued = _tokens(settings, user, workspace, membership.role, raw)
    await session.commit()
    return issued


async def logout(session: AsyncSession, *, refresh_token: str) -> None:
    """End one sign-in. Unknown tokens are ignored, so signing out twice is harmless."""
    row = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(refresh_token))
    )
    if row is not None:
        await _revoke_family(session, row.family_id)
        await session.commit()


async def change_password(
    session: AsyncSession,
    passwords: PasswordService,
    *,
    user: User,
    workspace_id: uuid.UUID,
    current_password: str,
    new_password: str,
) -> None:
    """Change the password and end every sign-in of that user, on every device."""
    if not await passwords.verify(current_password, user.password_hash):
        raise AppError("Current password is incorrect", code="invalid_password")
    user.password_hash = await passwords.hash(new_password)
    audit.record(
        session,
        workspace_id,
        Actor(ActorType.user, str(user.id), user.full_name),
        "user.password_changed",
        f"{user.full_name} changed their password and was signed out everywhere",
        target_type="user",
        target_id=user.id,
    )
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    await session.commit()
