from __future__ import annotations

import uuid

from fastapi import APIRouter, Query

from sahayak.api.deps import SessionDep, ViewerDep
from sahayak.models import Language
from sahayak.schemas.page import Page
from sahayak.schemas.store import CustomerDetail, CustomerOut, summarize_order
from sahayak.services import customers as customer_service
from sahayak.services.customers import CustomerRow

router = APIRouter(prefix="/customers", tags=["customers"])


def _out(row: CustomerRow) -> dict[str, object]:
    customer = row.customer
    return {
        "id": customer.id,
        "name": customer.name,
        "email": customer.email,
        "phone": customer.phone,
        "language": customer.language,
        "city": customer.city,
        "created_at": customer.created_at,
        "orders_count": row.orders_count,
        "lifetime_value_minor": row.lifetime_value_minor,
    }


@router.get("", response_model=Page[CustomerOut], summary="Customers, A to Z")
async def list_customers(
    principal: ViewerDep,
    session: SessionDep,
    q: str | None = Query(None, max_length=80, description="Name, email or phone contains"),
    language: Language | None = None,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[CustomerOut]:
    rows, total = await customer_service.list_customers(
        session, principal.workspace_id, q=q, language=language, limit=limit, offset=offset
    )
    items = [CustomerOut(**_out(row)) for row in rows]
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{customer_id}", response_model=CustomerDetail, summary="One customer and their latest orders"
)
async def read_customer(
    customer_id: uuid.UUID, principal: ViewerDep, session: SessionDep
) -> CustomerDetail:
    row, orders = await customer_service.get_customer(session, principal.workspace_id, customer_id)
    return CustomerDetail(**_out(row), recent_orders=[summarize_order(o) for o in orders])
