from typing import Any

import httpx
import pytest

from support import API, bearer, register

Team = dict[str, dict[str, Any]]


async def test_read_workspace(client: httpx.AsyncClient, team: Team) -> None:
    response = await client.get(f"{API}/workspace", headers=bearer(team["viewer"]))
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "StyleNest"
    assert body["timezone"] == "Asia/Kolkata"
    assert body["auto_approve_limit_minor"] == 200_000


async def test_update_changes_only_what_is_sent(client: httpx.AsyncClient, team: Team) -> None:
    owner = bearer(team["owner"])
    response = await client.patch(
        f"{API}/workspace",
        headers=owner,
        json={"name": "  StyleNest India  ", "auto_approve_limit_minor": 350_000},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "StyleNest India"
    assert body["auto_approve_limit_minor"] == 350_000
    assert body["return_window_days"] == 10  # untouched
    assert body["slug"] == "stylenest"  # links do not break when a store renames itself

    again = await client.get(f"{API}/workspace", headers=owner)
    assert again.json()["auto_approve_limit_minor"] == 350_000


async def test_timezone_must_be_a_real_iana_name(client: httpx.AsyncClient, team: Team) -> None:
    owner = bearer(team["owner"])
    ok = await client.patch(f"{API}/workspace", headers=owner, json={"timezone": "Asia/Tokyo"})
    assert ok.status_code == 200
    assert ok.json()["timezone"] == "Asia/Tokyo"

    for bad in ("Mars/Olympus", "asia/tokyo", "../etc/passwd"):
        response = await client.patch(f"{API}/workspace", headers=owner, json={"timezone": bad})
        assert response.status_code == 422, bad
        assert response.json()["error"]["code"] == "invalid_timezone"
    unchanged = await client.get(f"{API}/workspace", headers=owner)
    assert unchanged.json()["timezone"] == "Asia/Tokyo"


@pytest.mark.parametrize(
    "body",
    [
        {"auto_approve_limit_minor": -1},
        {"auto_approve_limit_minor": 100_000_001},
        {"return_window_days": -1},
        {"return_window_days": 91},
        {"name": "x"},
        {"name": None},
        {"currency": "USD"},  # not changeable here
        {"slug": "new-slug"},
    ],
)
async def test_invalid_updates_are_rejected(
    client: httpx.AsyncClient, team: Team, body: dict[str, Any]
) -> None:
    response = await client.patch(f"{API}/workspace", headers=bearer(team["owner"]), json=body)
    assert response.status_code == 422


async def test_an_empty_update_changes_nothing(client: httpx.AsyncClient, team: Team) -> None:
    owner = bearer(team["owner"])
    before = (await client.get(f"{API}/workspace", headers=owner)).json()
    response = await client.patch(f"{API}/workspace", headers=owner, json={})
    assert response.status_code == 200
    assert response.json() == before


async def test_workspaces_are_isolated(client: httpx.AsyncClient) -> None:
    first = await register(client, email="a@one.in", workspace_name="First Store")
    second = await register(client, email="b@two.in", workspace_name="Second Store")

    await client.patch(
        f"{API}/workspace", headers=bearer(first), json={"auto_approve_limit_minor": 999}
    )
    other = await client.get(f"{API}/workspace", headers=bearer(second))
    assert other.json()["name"] == "Second Store"
    assert other.json()["auto_approve_limit_minor"] == 200_000

    team = await client.get(f"{API}/team", headers=bearer(second))
    assert [member["email"] for member in team.json()] == ["b@two.in"]
