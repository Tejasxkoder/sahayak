"""Small helpers shared by the tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

PASSWORD = "correct horse battery"
API = "/api/v1"
# The moment the store tests pretend it is, so "delivered 4 days ago" is exactly four days.
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def client_for(app: FastAPI, *, raise_app_exceptions: bool = True) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def register(
    client: httpx.AsyncClient,
    *,
    email: str = "owner@stylenest.in",
    workspace_name: str = "StyleNest",
    full_name: str = "Riya Sharma",
    password: str = PASSWORD,
) -> dict[str, Any]:
    response = await client.post(
        f"{API}/auth/register",
        json={
            "workspace_name": workspace_name,
            "full_name": full_name,
            "email": email,
            "password": password,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def login(
    client: httpx.AsyncClient, email: str, password: str = PASSWORD, **extra: Any
) -> dict[str, Any]:
    response = await client.post(
        f"{API}/auth/login", json={"email": email, "password": password, **extra}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def add_member(
    client: httpx.AsyncClient,
    owner: dict[str, Any],
    email: str,
    role: str,
    *,
    full_name: str = "Team Member",
    password: str = PASSWORD,
) -> dict[str, Any]:
    response = await client.post(
        f"{API}/team",
        headers=bearer(owner),
        json={"email": email, "role": role, "full_name": full_name, "password": password},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def find_order(
    client: httpx.AsyncClient, caller: dict[str, Any], number: str
) -> dict[str, Any]:
    """The full detail of one order, looked up by its number, like SN-48213."""
    found = await client.get(f"{API}/orders", headers=bearer(caller), params={"q": number})
    assert found.status_code == 200, found.text
    matches = [order for order in found.json()["items"] if order["number"] == number]
    assert len(matches) == 1, f"expected one order numbered {number}, got {len(matches)}"
    detail = await client.get(f"{API}/orders/{matches[0]['id']}", headers=bearer(caller))
    assert detail.status_code == 200, detail.text
    return detail.json()


async def eligibility(
    client: httpx.AsyncClient,
    caller: dict[str, Any],
    order: dict[str, Any],
    *item_ids: str,
) -> dict[str, Any]:
    response = await client.get(
        f"{API}/orders/{order['id']}/return-eligibility",
        headers=bearer(caller),
        params=[("item_id", item_id) for item_id in item_ids],
    )
    assert response.status_code == 200, response.text
    return response.json()
