from typing import Any

import httpx
import pytest

from support import API, bearer, login

Team = dict[str, dict[str, Any]]

ALL_ROLES = ["viewer", "agent", "admin", "owner"]


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("path", ["/me", "/workspace", "/team"])
async def test_every_role_can_read(
    client: httpx.AsyncClient, team: Team, role: str, path: str
) -> None:
    response = await client.get(f"{API}{path}", headers=bearer(team[role]))
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("role", "status"),
    [("viewer", 403), ("agent", 403), ("admin", 200), ("owner", 200)],
)
async def test_changing_workspace_settings_needs_admin(
    client: httpx.AsyncClient, team: Team, role: str, status: int
) -> None:
    response = await client.patch(
        f"{API}/workspace", headers=bearer(team[role]), json={"return_window_days": 14}
    )
    assert response.status_code == status


@pytest.mark.parametrize(
    ("role", "status"),
    [("viewer", 403), ("agent", 403), ("admin", 201), ("owner", 201)],
)
async def test_adding_a_member_needs_admin(
    client: httpx.AsyncClient, team: Team, role: str, status: int
) -> None:
    response = await client.post(
        f"{API}/team",
        headers=bearer(team[role]),
        json={
            "email": f"new-{role}@stylenest.in",
            "role": "viewer",
            "full_name": "New Person",
            "password": "correct horse battery",
        },
    )
    assert response.status_code == status


async def test_a_refusal_says_which_role_is_needed(client: httpx.AsyncClient, team: Team) -> None:
    response = await client.patch(
        f"{API}/workspace", headers=bearer(team["agent"]), json={"name": "Hijacked"}
    )
    error = response.json()["error"]
    assert error["code"] == "insufficient_role"
    assert error["details"] == {"required": "admin", "current": "agent"}


async def test_a_demotion_applies_to_the_very_next_request(
    client: httpx.AsyncClient, team: Team
) -> None:
    """The role in the token is not trusted, so the old role never works after a change."""
    admin = team["admin"]
    before = await client.patch(
        f"{API}/workspace", headers=bearer(admin), json={"return_window_days": 12}
    )
    assert before.status_code == 200

    members = (await client.get(f"{API}/team", headers=bearer(team["owner"]))).json()
    admin_membership = next(m for m in members if m["email"] == "admin@stylenest.in")
    demote = await client.patch(
        f"{API}/team/{admin_membership['id']}",
        headers=bearer(team["owner"]),
        json={"role": "viewer"},
    )
    assert demote.status_code == 200

    after = await client.patch(
        f"{API}/workspace", headers=bearer(admin), json={"return_window_days": 13}
    )
    assert after.status_code == 403
    assert (await client.get(f"{API}/workspace", headers=bearer(admin))).status_code == 200


async def test_a_new_token_after_a_role_change_reports_the_new_role(
    client: httpx.AsyncClient, team: Team
) -> None:
    members = (await client.get(f"{API}/team", headers=bearer(team["owner"]))).json()
    agent_membership = next(m for m in members if m["email"] == "agent@stylenest.in")
    await client.patch(
        f"{API}/team/{agent_membership['id']}",
        headers=bearer(team["owner"]),
        json={"role": "admin"},
    )
    renewed = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": team["agent"]["refresh_token"]}
    )
    assert renewed.json()["role"] == "admin"
    assert (await login(client, "agent@stylenest.in"))["role"] == "admin"


async def test_a_removed_member_loses_access_immediately(
    client: httpx.AsyncClient, team: Team
) -> None:
    members = (await client.get(f"{API}/team", headers=bearer(team["owner"]))).json()
    viewer_membership = next(m for m in members if m["email"] == "viewer@stylenest.in")
    removed = await client.delete(
        f"{API}/team/{viewer_membership['id']}", headers=bearer(team["owner"])
    )
    assert removed.status_code == 204
    assert (await client.get(f"{API}/me", headers=bearer(team["viewer"]))).status_code == 401
