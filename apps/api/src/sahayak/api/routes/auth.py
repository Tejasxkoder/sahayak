from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from sahayak.api.deps import (
    ClientAddressDep,
    LimiterDep,
    PasswordsDep,
    PrincipalDep,
    SessionDep,
    SettingsDep,
)
from sahayak.core.errors import Unauthorized
from sahayak.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from sahayak.schemas.user import UserOut
from sahayak.schemas.workspace import WorkspaceOut
from sahayak.services import auth as auth_service
from sahayak.services.auth import IssuedTokens
from sahayak.services.login_guard import LoginGuard

router = APIRouter(prefix="/auth", tags=["auth"])


def _response(issued: IssuedTokens) -> TokenResponse:
    return TokenResponse(
        access_token=issued.access_token,
        refresh_token=issued.refresh_token,
        expires_in=issued.expires_in,
        user=UserOut.model_validate(issued.user),
        workspace=WorkspaceOut.model_validate(issued.workspace),
        role=issued.role,
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a workspace and its owner account",
)
async def register(
    body: RegisterRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    passwords: PasswordsDep,
) -> TokenResponse:
    issued = await auth_service.register(
        session,
        settings,
        passwords,
        workspace_name=body.workspace_name,
        full_name=body.full_name,
        email=body.email,
        password=body.password,
        user_agent=request.headers.get("user-agent"),
    )
    return _response(issued)


@router.post("/login", response_model=TokenResponse, summary="Sign in with email and password")
async def login(
    body: LoginRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    passwords: PasswordsDep,
    limiter: LimiterDep,
    address: ClientAddressDep,
) -> TokenResponse:
    guard = LoginGuard(limiter, settings)
    guard.check(body.email, address)
    try:
        issued = await auth_service.login(
            session,
            settings,
            passwords,
            email=body.email,
            password=body.password,
            workspace_slug=body.workspace_slug,
            user_agent=request.headers.get("user-agent"),
        )
    except Unauthorized:
        guard.failed(body.email, address)
        raise
    guard.succeeded(body.email, address)
    return _response(issued)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Trade a refresh token for a new access token and a new refresh token",
)
async def refresh(
    body: RefreshRequest, request: Request, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    issued = await auth_service.refresh(
        session,
        settings,
        refresh_token=body.refresh_token,
        user_agent=request.headers.get("user-agent"),
    )
    return _response(issued)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="End this sign-in",
)
async def logout(body: LogoutRequest, session: SessionDep) -> Response:
    await auth_service.logout(session, refresh_token=body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change your password and sign out everywhere",
)
async def change_password(
    body: ChangePasswordRequest,
    principal: PrincipalDep,
    session: SessionDep,
    passwords: PasswordsDep,
) -> Response:
    await auth_service.change_password(
        session,
        passwords,
        user=principal.user,
        workspace_id=principal.workspace_id,
        current_password=body.current_password,
        new_password=body.new_password,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
