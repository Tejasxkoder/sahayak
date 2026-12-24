from typing import Any

import httpx
import pytest

from support import API, PASSWORD, add_member, bearer, login, register

Team = dict[str, dict[str, Any]]


async def events(
    client: httpx.AsyncClient, caller: dict[str, Any], **params: Any
) -> dict[str, Any]:
    response = await client.get(f"{API}/audit", headers=bearer(caller), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def actions(page: dict[str, Any]) -> list[str]:
    return [event["action"] for event in page["items"]]


async def test_a_new_workspace_starts_its_log(client: httpx.AsyncClient) -> None:
    owner = await register(client)
    page = await events(client, owner)
    (created,) = page["items"]
    assert created["action"] == "workspace.created"
    assert created["actor_type"] == "user"
    assert created["actor_label"] == "Riya Sharma"
    assert created["details"] == {"slug": "stylenest"}
    assert created["target_type"] == "workspace"
    assert created["summary"] == "Riya Sharma created the workspace StyleNest"


async def test_team_changes_are_recorded_newest_first(
    client: httpx.AsyncClient, team: Team
) -> None:
    page = await events(client, team["owner"])
    assert actions(page) == ["member.added"] * 3 + ["workspace.created"]
    stamps = [event["created_at"] for event in page["items"]]
    assert stamps == sorted(stamps, reverse=True)
    added = page["items"][0]
    assert added["details"] == {"email": "viewer@stylenest.in", "role": "viewer"}
    assert "added Team Member (viewer@stylenest.in) as viewer" in added["summary"]


async def test_role_changes_and_removals_are_recorded(
    client: httpx.AsyncClient, team: Team
) -> None:
    owner = team["owner"]
    members = {
        m["email"]: m for m in (await client.get(f"{API}/team", headers=bearer(owner))).json()
    }
    agent = members["agent@stylenest.in"]
    await client.patch(f"{API}/team/{agent['id']}", headers=bearer(owner), json={"role": "admin"})
    await client.patch(f"{API}/team/{agent['id']}", headers=bearer(owner), json={"role": "admin"})
    viewer = members["viewer@stylenest.in"]
    assert (
        await client.delete(f"{API}/team/{viewer['id']}", headers=bearer(owner))
    ).status_code == 204

    changed = await events(client, owner, action="member.role_changed")
    (event,) = changed["items"]  # the second, identical change wrote nothing
    assert event["details"] == {"email": "agent@stylenest.in", "from": "agent", "to": "admin"}
    assert event["target_id"] == agent["id"]

    (removed,) = (await events(client, owner, action="member.removed"))["items"]
    assert removed["details"] == {"email": "viewer@stylenest.in", "role": "viewer"}


async def test_a_removed_persons_name_stays_in_the_log(
    client: httpx.AsyncClient, team: Team
) -> None:
    owner = team["owner"]
    members = (await client.get(f"{API}/team", headers=bearer(owner))).json()
    admin = next(m for m in members if m["email"] == "admin@stylenest.in")
    await client.delete(f"{API}/team/{admin['id']}", headers=bearer(owner))
    page = await events(client, owner, actor_type="user", limit=100)
    assert page["total"] >= 1
    assert all(event["actor_label"] for event in page["items"])


async def test_workspace_updates_record_what_changed(client: httpx.AsyncClient, team: Team) -> None:
    owner = bearer(team["owner"])
    await client.patch(
        f"{API}/workspace",
        headers=owner,
        json={"return_window_days": 14, "auto_approve_limit_minor": 300_000, "name": "StyleNest"},
    )
    (event,) = (await events(client, team["owner"], action="workspace.updated"))["items"]
    # The name was sent but did not change, so it is not in the log.
    assert event["details"]["changes"] == {
        "return_window_days": {"from": 10, "to": 14},
        "auto_approve_limit_minor": {"from": 200_000, "to": 300_000},
    }
    assert "return window from 10 to 14 days" in event["summary"]


async def test_an_update_that_changes_nothing_writes_nothing(
    client: httpx.AsyncClient, team: Team
) -> None:
    await client.patch(f"{API}/workspace", headers=bearer(team["owner"]), json={})
    await client.patch(
        f"{API}/workspace", headers=bearer(team["owner"]), json={"return_window_days": 10}
    )
    assert (await events(client, team["owner"], action="workspace.updated"))["total"] == 0


async def test_a_rejected_change_leaves_no_record(client: httpx.AsyncClient, team: Team) -> None:
    before = (await events(client, team["owner"]))["total"]
    bad = await client.patch(
        f"{API}/workspace", headers=bearer(team["owner"]), json={"timezone": "Mars/Olympus"}
    )
    assert bad.status_code == 422
    duplicate = await client.post(
        f"{API}/team",
        headers=bearer(team["owner"]),
        json={
            "email": "agent@stylenest.in",
            "role": "agent",
            "full_name": "Again",
            "password": PASSWORD,
        },
    )
    assert duplicate.status_code == 409
    assert (await events(client, team["owner"]))["total"] == before


async def test_changing_a_password_is_recorded_without_the_password(
    client: httpx.AsyncClient, team: Team
) -> None:
    response = await client.post(
        f"{API}/auth/password",
        headers=bearer(team["agent"]),
        json={"current_password": PASSWORD, "new_password": "a brand new passphrase"},
    )
    assert response.status_code == 204
    (event,) = (await events(client, team["owner"], action="user.password_changed"))["items"]
    assert event["target_type"] == "user"
    assert event["actor_type"] == "user"
    assert "passphrase" not in str(event) and PASSWORD not in str(event)


async def test_filters_combine(client: httpx.AsyncClient, team: Team) -> None:
    owner = team["owner"]
    workspace = await client.get(f"{API}/workspace", headers=bearer(owner))
    page = await events(
        client, owner, target_type="workspace", target_id=workspace.json()["id"], actor_type="user"
    )
    assert actions(page) == ["workspace.created"]
    assert (await events(client, owner, actor_type="agent"))["total"] == 0
    assert (await events(client, owner, actor_type="system"))["total"] == 0
    assert (await events(client, owner, action="no.such.action"))["total"] == 0


async def test_paging(client: httpx.AsyncClient, team: Team) -> None:
    first = await events(client, team["owner"], limit=2)
    second = await events(client, team["owner"], limit=2, offset=2)
    assert first["total"] == second["total"] == 4
    assert len(first["items"]) == len(second["items"]) == 2
    assert {e["id"] for e in first["items"]}.isdisjoint({e["id"] for e in second["items"]})


@pytest.mark.parametrize(
    ("role", "allowed"), [("owner", True), ("admin", True), ("agent", False), ("viewer", False)]
)
async def test_only_admins_and_owners_can_read_the_log(
    client: httpx.AsyncClient, team: Team, role: str, allowed: bool
) -> None:
    response = await client.get(f"{API}/audit", headers=bearer(team[role]))
    assert response.status_code == (200 if allowed else 403)


async def test_signing_in_is_required(client: httpx.AsyncClient) -> None:
    assert (await client.get(f"{API}/audit")).status_code == 401


async def test_each_workspace_has_its_own_log(client: httpx.AsyncClient, team: Team) -> None:
    other = await register(client, email="owner@other.in", workspace_name="Other", full_name="Sam")
    await add_member(client, other, "x@other.in", "agent")
    theirs = await events(client, other)
    assert actions(theirs) == ["member.added", "workspace.created"]
    mine = await events(client, team["owner"])
    assert not {e["id"] for e in mine["items"]} & {e["id"] for e in theirs["items"]}
    assert all("other.in" not in str(e) for e in mine["items"])
    assert (await login(client, "x@other.in"))["access_token"]
