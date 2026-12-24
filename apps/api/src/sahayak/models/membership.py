from __future__ import annotations

import enum
import uuid

from sqlalchemy import Enum, ForeignKey, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin


class Role(enum.StrEnum):
    """What someone may do in a workspace. Each role includes everything below it."""

    viewer = "viewer"  # read everything
    agent = "agent"  # work conversations and decide approvals
    admin = "admin"  # change settings, manage agents and team members
    owner = "owner"  # everything, including other admins

    @property
    def rank(self) -> int:
        return _RANK[self]

    def at_least(self, other: Role) -> bool:
        return self.rank >= other.rank


_RANK = {Role.viewer: 0, Role.agent: 1, Role.admin: 2, Role.owner: 3}


class Membership(IdMixin, CreatedAtMixin, Base):
    """Links a user to a workspace with a role."""

    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_memberships_workspace_user"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[Role] = mapped_column(
        Enum(
            Role,
            name="member_role",
            native_enum=False,
            length=16,
            validate_strings=True,
            values_callable=lambda roles: [role.value for role in roles],
        )
    )
