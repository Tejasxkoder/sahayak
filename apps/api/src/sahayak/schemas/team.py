from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel

from sahayak.models.membership import Role
from sahayak.schemas.common import Email, Password, PersonName


class MemberOut(BaseModel):
    id: uuid.UUID  # the membership id, which is what the other team endpoints take
    user_id: uuid.UUID
    email: str
    full_name: str
    role: Role
    joined_at: datetime
    last_login_at: datetime | None


class MemberCreate(BaseModel):
    """Add someone to the workspace.

    A person who already has an account is simply added, and the name and password are ignored.
    For a new person both are required, because there is no email invite yet: the admin sets a
    first password and the person changes it after signing in.
    """

    email: Email
    role: Role
    full_name: PersonName | None = None
    password: Password | None = None


class MemberUpdate(BaseModel):
    role: Role
