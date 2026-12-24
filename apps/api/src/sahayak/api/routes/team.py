from __future__ import annotations

import uuid

from fastapi import APIRouter, Response, status

from sahayak.api.deps import AdminDep, PasswordsDep, SessionDep, ViewerDep
from sahayak.models import Membership, User
from sahayak.schemas.team import MemberCreate, MemberOut, MemberUpdate
from sahayak.services import team as team_service

router = APIRouter(prefix="/team", tags=["team"])


def _member(membership: Membership, user: User) -> MemberOut:
    return MemberOut(
        id=membership.id,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=membership.role,
        joined_at=membership.created_at,
        last_login_at=user.last_login_at,
    )


@router.get("", response_model=list[MemberOut], summary="Everyone in the workspace")
async def list_team(principal: ViewerDep, session: SessionDep) -> list[MemberOut]:
    members = await team_service.list_members(session, principal.workspace_id)
    return [_member(membership, user) for membership, user in members]


@router.post(
    "",
    response_model=MemberOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add a team member",
)
async def add_member(
    body: MemberCreate, principal: AdminDep, session: SessionDep, passwords: PasswordsDep
) -> MemberOut:
    membership, user = await team_service.add_member(
        session,
        passwords,
        actor=principal.actor,
        workspace_id=principal.workspace_id,
        email=body.email,
        role=body.role,
        full_name=body.full_name,
        password=body.password,
    )
    return _member(membership, user)


@router.patch("/{membership_id}", response_model=MemberOut, summary="Change a member's role")
async def change_role(
    membership_id: uuid.UUID, body: MemberUpdate, principal: AdminDep, session: SessionDep
) -> MemberOut:
    membership, user = await team_service.change_role(
        session,
        actor=principal.actor,
        workspace_id=principal.workspace_id,
        membership_id=membership_id,
        new_role=body.role,
    )
    return _member(membership, user)


@router.delete(
    "/{membership_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member and end their sign-ins",
)
async def remove_member(
    membership_id: uuid.UUID, principal: AdminDep, session: SessionDep
) -> Response:
    await team_service.remove_member(
        session,
        actor=principal.actor,
        workspace_id=principal.workspace_id,
        membership_id=membership_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
