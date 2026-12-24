"""Loading example data. The same function backs the console button and the command line."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.seed.stylenest import SeedResult, load_stylenest
from sahayak.services import audit
from sahayak.services.audit import Actor

__all__ = ["SeedResult", "load_demo_data"]


async def load_demo_data(
    session: AsyncSession, workspace_id: uuid.UUID, actor: Actor, *, now: datetime
) -> SeedResult:
    """Load the StyleNest example store, write it to the audit log and commit."""
    result = await load_stylenest(session, workspace_id, now=now)
    audit.record(
        session,
        workspace_id,
        actor,
        "workspace.demo_data_loaded",
        f"{actor.label} loaded the StyleNest example data "
        f"({result.customers} customers, {result.orders} orders)",
        target_type="workspace",
        target_id=workspace_id,
        details={
            "customers": result.customers,
            "products": result.products,
            "orders": result.orders,
            "refunds": result.refunds,
        },
    )
    await session.commit()
    return result
