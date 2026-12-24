"""Alembic environment. Runs migrations through the same async engine the API uses."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection

import sahayak.models  # noqa: F401  (registers every table on Base.metadata)
from sahayak.core.config import get_settings
from sahayak.db.base import Base
from sahayak.db.session import make_engine

config = context.config
# Tests set this so alembic does not replace the test runner's logging setup.
if config.config_file_name is not None and not config.attributes.get("skip_logging", False):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    # ``attributes["url"]`` lets tests aim at a temporary database without touching the environment.
    return config.attributes.get("url") or get_settings().async_database_url


def _configure(**kwargs: object) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=True,
        # SQLite cannot alter columns in place, so alembic rebuilds the table instead.
        render_as_batch=_url().startswith("sqlite"),
        **kwargs,
    )


def run_migrations_offline() -> None:
    """Print the SQL instead of running it: ``alembic upgrade head --sql``."""
    _configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = make_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
