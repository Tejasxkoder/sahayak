import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from sahayak.api.deps import get_now
from sahayak.models import AuditEvent, Customer, Order, OrderItem, Product, Refund, Workspace
from sahayak.seed import __main__ as seed_cli
from sahayak.seed.stylenest import HERO_ORDERS, PRODUCTS, build_plan
from support import API, NOW, bearer, find_order, register

Team = dict[str, dict[str, Any]]


async def total(client: httpx.AsyncClient, caller: dict[str, Any], path: str) -> int:
    response = await client.get(f"{API}/{path}", headers=bearer(caller), params={"limit": 1})
    assert response.status_code == 200
    return response.json()["total"]


# ---- the plan, without a database -----------------------------------------------------------


def test_the_same_day_always_gives_the_same_store() -> None:
    first = build_plan(uuid.uuid4(), NOW)
    second = build_plan(uuid.uuid4(), NOW)
    assert [o.number for o in first.orders] == [o.number for o in second.orders]
    assert [o.total_minor for o in first.orders] == [o.total_minor for o in second.orders]
    assert [c.email for c in first.customers] == [c.email for c in second.customers]


def test_the_plan_is_internally_consistent() -> None:
    plan = build_plan(uuid.uuid4(), NOW)
    numbers = [order.number for order in plan.orders]
    assert len(numbers) == len(set(numbers))
    assert len({c.email for c in plan.customers}) == len(plan.customers)
    assert len(plan.products) == len(PRODUCTS)

    items_by_order: dict[uuid.UUID, list[OrderItem]] = {}
    for item in plan.items:
        items_by_order.setdefault(item.order_id, []).append(item)
    for order in plan.orders:
        lines = items_by_order[order.id]
        assert order.subtotal_minor == sum(line.line_total_minor for line in lines)
        assert order.total_minor == order.subtotal_minor + order.shipping_minor
        assert order.shipping_minor == (0 if order.subtotal_minor >= 149_900 else 9_900)
        assert sorted(line.position for line in lines) == list(range(len(lines)))
        assert (order.delivered_at is not None) == (order.status.value == "delivered")
        assert order.placed_at <= NOW

    lines_by_id = {item.id: item for item in plan.items}
    for refund in plan.refunds:
        assert refund.amount_minor == lines_by_id[refund.order_item_id].line_total_minor


def test_every_hero_order_is_in_the_plan() -> None:
    numbers = {order.number for order in build_plan(uuid.uuid4(), NOW).orders}
    assert {spec.number for spec in HERO_ORDERS} <= numbers


# ---- the endpoint ---------------------------------------------------------------------------


async def test_the_owner_loads_the_example_store(client: httpx.AsyncClient, team: Team) -> None:
    response = await client.post(f"{API}/workspace/demo-data", headers=bearer(team["owner"]))
    assert response.status_code == 201
    counts = response.json()
    assert counts["products"] == 22
    assert counts["customers"] >= 40
    assert counts["orders"] >= 90
    assert counts["refunds"] >= 1

    owner = team["owner"]
    assert await total(client, owner, "customers") == counts["customers"]
    assert await total(client, owner, "orders") == counts["orders"]


@pytest.mark.parametrize("role", ["admin", "agent", "viewer"])
async def test_only_the_owner_can_load_it(client: httpx.AsyncClient, team: Team, role: str) -> None:
    response = await client.post(f"{API}/workspace/demo-data", headers=bearer(team[role]))
    assert response.status_code == 403
    assert await total(client, team["owner"], "orders") == 0


async def test_signing_in_is_required(client: httpx.AsyncClient) -> None:
    response = await client.post(f"{API}/workspace/demo-data")
    assert response.status_code == 401


async def test_it_only_loads_into_an_empty_workspace(
    client: httpx.AsyncClient, store: Team
) -> None:
    owner = store["owner"]
    before = await total(client, owner, "orders")
    again = await client.post(f"{API}/workspace/demo-data", headers=bearer(owner))
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_has_data"
    assert await total(client, owner, "orders") == before


async def test_loading_is_written_to_the_audit_log(client: httpx.AsyncClient, store: Team) -> None:
    response = await client.get(
        f"{API}/audit",
        headers=bearer(store["owner"]),
        params={"action": "workspace.demo_data_loaded"},
    )
    (event,) = response.json()["items"]
    assert event["actor_type"] == "user"
    assert event["actor_label"] == "Riya Sharma"
    assert event["details"]["orders"] >= 90
    assert "StyleNest example data" in event["summary"]


async def test_each_workspace_gets_its_own_copy(client: httpx.AsyncClient, store: Team) -> None:
    other = await register(
        client, email="owner@other.in", workspace_name="Other Store", full_name="Sam Roy"
    )
    assert await total(client, other, "orders") == 0
    assert await total(client, other, "customers") == 0

    # The same emails and order numbers are fine in another workspace.
    response = await client.post(f"{API}/workspace/demo-data", headers=bearer(other))
    assert response.status_code == 201
    mine = await find_order(client, store["owner"], "SN-48213")
    theirs = await find_order(client, other, "SN-48213")
    assert mine["id"] != theirs["id"]
    assert mine["total_minor"] == theirs["total_minor"]


async def test_the_clock_decides_where_the_dates_fall(
    app: FastAPI, client: httpx.AsyncClient, team: Team
) -> None:
    app.dependency_overrides[get_now] = lambda: NOW
    await client.post(f"{API}/workspace/demo-data", headers=bearer(team["owner"]))
    order = await find_order(client, team["owner"], "SN-48213")
    assert order["delivered_at"].startswith("2026-12-10T10:00:00")  # four days before NOW


async def test_rows_in_the_database_match_what_the_api_reports(
    client: httpx.AsyncClient, store: Team, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as session:
        counts = {
            model.__name__: await session.scalar(select(func.count()).select_from(model))
            for model in (Customer, Product, Order, OrderItem, Refund)
        }
    assert counts["Product"] == 22
    assert counts["Order"] == await total(client, store["owner"], "orders")
    assert counts["OrderItem"] > counts["Order"]
    assert counts["Refund"] >= 1


# ---- the command line -----------------------------------------------------------------------


async def test_the_command_loads_a_workspace_by_slug(
    client: httpx.AsyncClient,
    team: Team,
    sessionmaker: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await seed_cli.run("no-such-store", engine=engine) == 1
    assert "No workspace with the slug" in capsys.readouterr().out

    assert await seed_cli.run("stylenest", engine=engine) == 0
    assert "Loaded" in capsys.readouterr().out
    assert await total(client, team["owner"], "orders") >= 90

    assert await seed_cli.run("stylenest", engine=engine) == 1  # already has data
    assert "already has store data" in capsys.readouterr().out

    async with sessionmaker() as session:
        event = await session.scalar(
            select(AuditEvent).where(AuditEvent.action == "workspace.demo_data_loaded")
        )
        workspace = await session.scalar(select(Workspace).where(Workspace.slug == "stylenest"))
    assert event is not None and workspace is not None
    assert event.actor_type.value == "system"
    assert event.workspace_id == workspace.id
