"""Dependencies shared by the routes: settings, database session, and who is calling."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.errors import Forbidden, Unauthorized
from sahayak.core.ratelimit import RateLimiter, client_address
from sahayak.core.security import PasswordService, TokenError, TokenExpired, decode_access_token
from sahayak.db.session import get_session
from sahayak.knowledge import Embedder
from sahayak.llm import FallbackLLM
from sahayak.models import ActorType, Membership, Role, User
from sahayak.services.audit import Actor
from sahayak.voice import Voice

SessionDep = Annotated[AsyncSession, Depends(get_session)]

_bearer = HTTPBearer(auto_error=False, description="Access token returned by /auth/login")


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_llm(request: Request) -> FallbackLLM:
    return request.app.state.llm


def get_embedder(request: Request) -> Embedder:
    return request.app.state.embedder


def get_voice(request: Request) -> Voice:
    return request.app.state.voice


def get_limiter(request: Request) -> RateLimiter:
    return request.app.state.limiter


def get_client_address(
    request: Request, settings: Annotated[Settings, Depends(get_app_settings)]
) -> str:
    return client_address(request, settings)


def get_passwords(request: Request) -> PasswordService:
    return request.app.state.passwords


def get_now() -> datetime:
    """The current time. A dependency so a test can pin it and check the day-by-day rules."""
    return utcnow()


NowDep = Annotated[datetime, Depends(get_now)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
LLMDep = Annotated[FallbackLLM, Depends(get_llm)]
EmbedderDep = Annotated[Embedder, Depends(get_embedder)]
VoiceDep = Annotated[Voice, Depends(get_voice)]
PasswordsDep = Annotated[PasswordService, Depends(get_passwords)]
LimiterDep = Annotated[RateLimiter, Depends(get_limiter)]
ClientAddressDep = Annotated[str, Depends(get_client_address)]


@dataclass(frozen=True, slots=True)
class Principal:
    """The signed-in caller, as the database knows them right now."""

    user: User
    workspace_id: uuid.UUID
    membership_id: uuid.UUID
    role: Role

    @property
    def actor(self) -> Actor:
        """This caller as the audit log writes them down."""
        return Actor(ActorType.user, str(self.user.id), self.user.full_name, self.role)


async def get_principal(
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None:
        raise Unauthorized(
            "Send an access token as 'Authorization: Bearer <token>'", code="missing_token"
        )
    try:
        claims = decode_access_token(settings, credentials.credentials)
    except TokenExpired as exc:
        raise Unauthorized("Access token expired, refresh it", code="token_expired") from exc
    except TokenError as exc:
        raise Unauthorized("Access token is not valid", code="invalid_token") from exc

    # The role in the token is ignored on purpose. Reading it from the database means a demoted
    # or removed member loses access on their very next request, not when the token runs out.
    row = (
        await session.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.workspace_id == claims.workspace_id,
                Membership.user_id == claims.user_id,
                User.is_active.is_(True),
            )
        )
    ).first()
    if row is None:
        raise Unauthorized("Access token is not valid", code="invalid_token")
    membership, user = row
    return Principal(
        user=user,
        workspace_id=membership.workspace_id,
        membership_id=membership.id,
        role=membership.role,
    )


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def require_role(minimum: Role) -> Callable[[Principal], Awaitable[Principal]]:
    """Dependency factory: ``Depends(require_role(Role.admin))`` lets admins and owners in."""

    async def dependency(principal: PrincipalDep) -> Principal:
        if not principal.role.at_least(minimum):
            raise Forbidden(
                f"This needs the {minimum.value} role or higher",
                code="insufficient_role",
                details={"required": minimum.value, "current": principal.role.value},
            )
        return principal

    return dependency


ViewerDep = Annotated[Principal, Depends(require_role(Role.viewer))]
AgentDep = Annotated[Principal, Depends(require_role(Role.agent))]
AdminDep = Annotated[Principal, Depends(require_role(Role.admin))]
OwnerDep = Annotated[Principal, Depends(require_role(Role.owner))]
