"""Who is in a workspace and what they may do.

Rules, enforced here and not only in the UI:
  * owners manage everyone, admins manage only agents and viewers
  * nobody can be given or take away a role above what their own role allows
  * a workspace always keeps at least one owner
  * a removed member's sign-ins end at once
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.clock import utcnow
from sahayak.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from sahayak.core.security import PasswordService
from sahayak.models import Membership, RefreshToken, Role, User
from sahayak.services import audit
from sahayak.services.audit import Actor

_ADMIN_MANAGEABLE = {Role.agent, Role.viewer}


def can_manage(actor: Role, target: Role) -> bool:
    """May someone with role ``actor`` hand out, change or remove the role ``target``?"""
    return actor is Role.owner or (actor is Role.admin and target in _ADMIN_MANAGEABLE)


def _actor_role(actor: Actor) -> Role:
    if actor.role is None:  # only people hold roles, and only people manage a team
        raise Forbidden("Only team members can manage the team", code="role_not_allowed")
    return actor.role


def _not_allowed(actor: Role, target: Role) -> Forbidden:
    return Forbidden(
        f"A {actor.value} cannot manage the {target.value} role", code="role_not_allowed"
    )


async def list_members(
    session: AsyncSession, workspace_id: uuid.UUID
) -> list[tuple[Membership, User]]:
    rows = await session.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == workspace_id)
        .order_by(Membership.created_at, Membership.id)
    )
    return [(membership, user) for membership, user in rows.all()]


async def _get_member(
    session: AsyncSession, workspace_id: uuid.UUID, membership_id: uuid.UUID
) -> tuple[Membership, User]:
    # Scoped by workspace, so an id from another workspace looks exactly like a missing one.
    row = (
        await session.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(Membership.id == membership_id, Membership.workspace_id == workspace_id)
        )
    ).first()
    if row is None:
        raise NotFound("Member not found", code="member_not_found")
    return row[0], row[1]


async def _require_another_owner(
    session: AsyncSession, workspace_id: uuid.UUID, membership_id: uuid.UUID
) -> None:
    others = await session.scalar(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.workspace_id == workspace_id,
            Membership.role == Role.owner,
            Membership.id != membership_id,
        )
    )
    if not others:
        raise Conflict("A workspace needs at least one owner", code="last_owner")


async def add_member(
    session: AsyncSession,
    passwords: PasswordService,
    *,
    actor: Actor,
    workspace_id: uuid.UUID,
    email: str,
    role: Role,
    full_name: str | None,
    password: str | None,
) -> tuple[Membership, User]:
    actor_role = _actor_role(actor)
    if not can_manage(actor_role, role):
        raise _not_allowed(actor_role, role)

    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        if not full_name or not password:
            raise Unprocessable(
                "full_name and password are required for someone without an account yet",
                code="new_user_needs_details",
            )
        user = User(email=email, full_name=full_name, password_hash=await passwords.hash(password))
        session.add(user)
        await session.flush()
    elif await session.scalar(
        select(Membership.id).where(
            Membership.workspace_id == workspace_id, Membership.user_id == user.id
        )
    ):
        raise Conflict("This person is already a member", code="already_member")

    membership = Membership(workspace_id=workspace_id, user_id=user.id, role=role)
    session.add(membership)
    try:
        await session.flush()
        audit.record(
            session,
            workspace_id,
            actor,
            "member.added",
            f"{actor.label} added {user.full_name} ({user.email}) as {role.value}",
            target_type="member",
            target_id=membership.id,
            details={"email": user.email, "role": role.value},
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise Conflict("This person is already a member", code="already_member") from exc
    return membership, user


async def change_role(
    session: AsyncSession,
    *,
    actor: Actor,
    workspace_id: uuid.UUID,
    membership_id: uuid.UUID,
    new_role: Role,
) -> tuple[Membership, User]:
    actor_role = _actor_role(actor)
    membership, user = await _get_member(session, workspace_id, membership_id)
    for role in (membership.role, new_role):
        if not can_manage(actor_role, role):
            raise _not_allowed(actor_role, role)
    if membership.role is Role.owner and new_role is not Role.owner:
        await _require_another_owner(session, workspace_id, membership.id)
    old_role = membership.role
    if old_role is not new_role:
        membership.role = new_role
        audit.record(
            session,
            workspace_id,
            actor,
            "member.role_changed",
            f"{actor.label} changed the role of {user.full_name} "
            f"from {old_role.value} to {new_role.value}",
            target_type="member",
            target_id=membership.id,
            details={"email": user.email, "from": old_role.value, "to": new_role.value},
        )
    await session.commit()
    return membership, user


async def remove_member(
    session: AsyncSession,
    *,
    actor: Actor,
    workspace_id: uuid.UUID,
    membership_id: uuid.UUID,
) -> None:
    actor_role = _actor_role(actor)
    membership, user = await _get_member(session, workspace_id, membership_id)
    if not can_manage(actor_role, membership.role):
        raise _not_allowed(actor_role, membership.role)
    if membership.role is Role.owner:
        await _require_another_owner(session, workspace_id, membership.id)

    audit.record(
        session,
        workspace_id,
        actor,
        "member.removed",
        f"{actor.label} removed {user.full_name} ({user.email}) from the workspace",
        target_type="member",
        target_id=membership.id,
        details={"email": user.email, "role": membership.role.value},
    )
    await session.execute(delete(Membership).where(Membership.id == membership.id))
    # Their access tokens stop working immediately because every request re-checks membership.
    # Revoking the refresh tokens stops them from getting new ones.
    await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user.id,
            RefreshToken.workspace_id == workspace_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
    )
    await session.commit()
