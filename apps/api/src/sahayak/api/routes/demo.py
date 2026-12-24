from __future__ import annotations

from fastapi import APIRouter, status

from sahayak.api.deps import NowDep, OwnerDep, SessionDep
from sahayak.schemas.store import DemoDataOut
from sahayak.seed import load_demo_data

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.post(
    "/demo-data",
    response_model=DemoDataOut,
    status_code=status.HTTP_201_CREATED,
    summary="Load the StyleNest example store into an empty workspace (owner only)",
)
async def demo_data(principal: OwnerDep, session: SessionDep, now: NowDep) -> DemoDataOut:
    """For trying Sahayak out: customers, products, orders and a few refunds, all invented."""
    result = await load_demo_data(session, principal.workspace_id, principal.actor, now=now)
    return DemoDataOut(
        customers=result.customers,
        products=result.products,
        orders=result.orders,
        refunds=result.refunds,
    )
