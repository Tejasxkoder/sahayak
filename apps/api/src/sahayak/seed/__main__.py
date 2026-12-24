"""Load the example store into a workspace:  python -m sahayak.seed --slug stylenest"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from sahayak.core.clock import utcnow
from sahayak.core.config import get_settings
from sahayak.core.errors import AppError
from sahayak.db.session import make_engine, make_sessionmaker
from sahayak.models import ActorType, Workspace
from sahayak.seed import load_demo_data
from sahayak.services.audit import Actor


async def run(slug: str, *, engine: AsyncEngine | None = None) -> int:
    """Returns the exit code. Pass an engine to reuse one, otherwise the settings pick it."""
    own_engine = engine is None
    engine = engine or make_engine(get_settings().async_database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            workspace = await session.scalar(select(Workspace).where(Workspace.slug == slug))
            if workspace is None:
                print(f"No workspace with the slug '{slug}'. Sign up in the console first.")
                return 1
            actor = Actor(ActorType.system, None, "seed command")
            try:
                result = await load_demo_data(session, workspace.id, actor, now=utcnow())
            except AppError as error:
                print(error.message)
                return 1
    finally:
        if own_engine:
            await engine.dispose()
    print(
        f"Loaded {result.customers} customers, {result.products} products, "
        f"{result.orders} orders and {result.refunds} refunds into '{slug}'."
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Load the StyleNest example store.")
    parser.add_argument("--slug", required=True, help="slug of an existing, empty workspace")
    sys.exit(asyncio.run(run(parser.parse_args().slug)))


if __name__ == "__main__":
    main()
