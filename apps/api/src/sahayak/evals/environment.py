"""An isolated copy of the example store for each case, so one case's refunds never leak into
another and the cases can run side by side.

The store is built once as a SQLite file (a workspace, an owner, the StyleNest example data and
the example help articles). Each case gets a copy of the file and its own app, and talks to it
through the same HTTP API a customer's chat would.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI

import sahayak.models  # noqa: F401  (registers every table)
from sahayak.api.deps import get_now
from sahayak.core.config import Settings
from sahayak.db.base import Base
from sahayak.db.session import make_engine
from sahayak.knowledge import Embedder
from sahayak.llm import FallbackLLM
from sahayak.main import create_app

API = "/api/v1"
# The same frozen clock the test-suite uses, so "delivered 4 days ago" is exactly four days.
EVAL_NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
OWNER_EMAIL = "evals@stylenest.example"
OWNER_PASSWORD = "eval run password 2026"


def eval_settings(base: Settings, database: Path) -> Settings:
    return base.model_copy(
        update={
            "env": "test",  # cheap password hashing, no production-only checks
            "database_url": f"sqlite+aiosqlite:///{database}",
            "secret_key": "evals-only-secret-key-that-is-long-enough-0123456789",
            "log_level": "WARNING",
        }
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://evals", timeout=120.0
    )


def _app(settings: Settings, engine: object, llm: FallbackLLM, embedder: Embedder) -> FastAPI:
    app = create_app(settings, engine=engine, llm=llm, embedder=embedder)  # type: ignore[arg-type]
    app.dependency_overrides[get_now] = lambda: EVAL_NOW
    return app


def headers(tokens: dict[str, str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def build_template(base: Settings, llm: FallbackLLM, embedder: Embedder, path: Path) -> None:
    settings = eval_settings(base, path)
    engine = make_engine(settings.async_database_url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    app = _app(settings, engine, llm, embedder)
    async with _client(app) as client:
        registered = await client.post(
            f"{API}/auth/register",
            json={
                "workspace_name": "StyleNest",
                "full_name": "Evals Runner",
                "email": OWNER_EMAIL,
                "password": OWNER_PASSWORD,
            },
        )
        registered.raise_for_status()
        auth = headers(registered.json())
        (await client.post(f"{API}/workspace/demo-data", headers=auth)).raise_for_status()
        (await client.post(f"{API}/knowledge/examples", headers=auth)).raise_for_status()
    await engine.dispose()


class CaseEnvironment:
    """One case's private copy of the store. Use as an async context manager."""

    def __init__(
        self,
        base: Settings,
        llm: FallbackLLM,
        embedder: Embedder,
        template: Path,
        workdir: Path,
        name: str,
    ) -> None:
        self._path = workdir / f"{name}.db"
        shutil.copyfile(template, self._path)
        self._settings = eval_settings(base, self._path)
        self._engine = make_engine(self._settings.async_database_url)
        self._app = _app(self._settings, self._engine, llm, embedder)
        self.client = _client(self._app)
        self.auth: dict[str, str] = {}

    async def __aenter__(self) -> CaseEnvironment:
        response = await self.client.post(
            f"{API}/auth/login", json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}
        )
        response.raise_for_status()
        self.auth = headers(response.json())
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.client.aclose()
        await self._engine.dispose()
        self._path.unlink(missing_ok=True)
