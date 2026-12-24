from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import sahayak.models  # noqa: F401  (registers every table)
from sahayak.api.deps import get_now
from sahayak.core.config import Settings
from sahayak.db.base import Base
from sahayak.db.session import make_engine
from sahayak.main import create_app
from support import API, NOW, add_member, bearer, client_for, login, register

# Set this to run the whole suite against a real Postgres. The database is wiped for every test.
TEST_DATABASE_URL = os.environ.get("SAHAYAK_TEST_DATABASE_URL")


@pytest.fixture
def settings() -> Settings:
    # _env_file=None keeps a developer's own .env out of the tests.
    return Settings(
        _env_file=None,
        env="test",
        database_url=TEST_DATABASE_URL or "sqlite+aiosqlite://",
        secret_key="test-secret-key-that-is-long-enough-0123456789",
        log_level="WARNING",
        llm_providers=["mock"],  # no test reaches a real AI model
        embeddings_provider="local",  # nor a real embedding service
        agent_max_steps=6,
        rate_limit_enabled=False,  # a test that checks a limit turns it on itself
        webhook_worker_enabled=False,
    )


@pytest_asyncio.fixture
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(settings.async_database_url)
    async with engine.begin() as connection:
        if TEST_DATABASE_URL:
            await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield engine
    if TEST_DATABASE_URL:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def app(settings: Settings, engine: AsyncEngine) -> FastAPI:
    return create_app(settings, engine=engine)


@pytest.fixture
def sessionmaker(app: FastAPI) -> async_sessionmaker[AsyncSession]:
    return app.state.sessionmaker


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(app) as client:
        yield client


@pytest_asyncio.fixture
async def team(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    """One workspace with a signed-in member for each role, keyed by role name."""
    members = {"owner": await register(client)}
    for role in ("admin", "agent", "viewer"):
        await add_member(client, members["owner"], f"{role}@stylenest.in", role)
        members[role] = await login(client, f"{role}@stylenest.in")
    return members


@pytest_asyncio.fixture
async def store(
    app: FastAPI, client: httpx.AsyncClient, team: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The team, in a workspace that has the StyleNest example data and a frozen clock."""
    app.dependency_overrides[get_now] = lambda: NOW
    response = await client.post(f"{API}/workspace/demo-data", headers=bearer(team["owner"]))
    assert response.status_code == 201, response.text
    return team
