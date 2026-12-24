from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from sahayak.models.membership import Role
from sahayak.schemas.common import Email, Name, Password, PersonName
from sahayak.schemas.user import UserOut
from sahayak.schemas.workspace import WorkspaceOut

RefreshTokenValue = Annotated[str, StringConstraints(min_length=20, max_length=200)]


class RegisterRequest(BaseModel):
    workspace_name: Name
    full_name: PersonName
    email: Email
    password: Password


class LoginRequest(BaseModel):
    email: Email
    password: str = Field(min_length=1, max_length=128)
    # Only needed when the same email belongs to more than one workspace.
    workspace_slug: str | None = Field(default=None, max_length=60)


class RefreshRequest(BaseModel):
    refresh_token: RefreshTokenValue


class LogoutRequest(BaseModel):
    refresh_token: RefreshTokenValue


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: Password


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Seconds until the access token expires")
    user: UserOut
    workspace: WorkspaceOut
    role: Role


class MeResponse(BaseModel):
    user: UserOut
    workspace: WorkspaceOut
    role: Role
