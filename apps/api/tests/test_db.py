from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sahayak.db.types import UTCDateTime
from sahayak.models import Membership, Role, User, Workspace


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        UTCDateTime().process_bind_param(datetime(2026, 1, 1, 12, 0), None)  # type: ignore[arg-type]


async def test_timestamps_come_back_as_aware_utc(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    async with sessionmaker() as session:
        session.add(
            User(
                email="a@stylenest.in",
                full_name="A",
                password_hash="x",
                last_login_at=datetime(2026, 1, 1, 17, 30, tzinfo=ist),
            )
        )
        await session.commit()
    async with sessionmaker() as session:
        user = await session.scalar(select(User))
        assert user is not None
        assert user.last_login_at == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
        assert user.last_login_at.utcoffset() == timedelta(0)
        assert user.created_at.tzinfo is not None


async def test_workspace_defaults(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as session:
        session.add(Workspace(name="StyleNest", slug="stylenest"))
        await session.commit()
        workspace = await session.scalar(select(Workspace))
        assert workspace is not None
        assert (workspace.currency, workspace.timezone) == ("INR", "Asia/Kolkata")
        assert workspace.auto_approve_limit_minor == 200_000
        assert workspace.return_window_days == 10


async def test_database_enforces_foreign_keys_and_check_constraints(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    import uuid

    async with sessionmaker() as session:
        session.add(Membership(workspace_id=uuid.uuid4(), user_id=uuid.uuid4(), role=Role.viewer))
        with pytest.raises(IntegrityError):
            await session.commit()
    async with sessionmaker() as session:
        session.add(Workspace(name="Bad", slug="bad", return_window_days=500))
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_deleting_a_workspace_removes_its_memberships(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        workspace = Workspace(name="StyleNest", slug="stylenest")
        user = User(email="a@stylenest.in", full_name="A", password_hash="x")
        session.add_all([workspace, user])
        await session.flush()
        session.add(Membership(workspace_id=workspace.id, user_id=user.id, role=Role.owner))
        await session.commit()

        await session.delete(workspace)
        await session.commit()
        assert await session.scalar(select(Membership)) is None
        assert await session.scalar(select(User)) is not None


def test_role_ordering() -> None:
    assert Role.owner.at_least(Role.admin)
    assert Role.admin.at_least(Role.admin)
    assert Role.agent.at_least(Role.viewer)
    assert not Role.agent.at_least(Role.admin)
    assert not Role.viewer.at_least(Role.agent)
    assert [role.value for role in sorted(Role, key=lambda r: r.rank)] == [
        "viewer",
        "agent",
        "admin",
        "owner",
    ]
