import uuid
from typing import Any

import httpx
import pytest

from sahayak.models import Role
from sahayak.services.team import can_manage
from support import API, PASSWORD, add_member, bearer, login, register

Team = dict[str, dict[str, Any]]


@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        (Role.owner, Role.owner, True),
        (Role.owner, Role.admin, True),
        (Role.owner, Role.viewer, True),
        (Role.admin, Role.owner, False),
        (Role.admin, Role.admin, False),
        (Role.admin, Role.agent, True),
        (Role.admin, Role.viewer, True),
        (Role.agent, Role.viewer, False),
        (Role.viewer, Role.viewer, False),
    ],
)
def test_who_can_manage_which_role(actor: Role, target: Role, allowed: bool) -> None:
    assert can_manage(actor, target) is allowed


async def members(client: httpx.AsyncClient, caller: dict[str, Any]) -> dict[str, dict[str, Any]]:
    response = await client.get(f"{API}/team", headers=bearer(caller))
    assert response.status_code == 200
    return {member["email"]: member for member in response.json()}


async def test_list_shows_everyone_with_their_roles(client: httpx.AsyncClient, team: Team) -> None:
    listed = await members(client, team["viewer"])
    assert {email: m["role"] for email, m in listed.items()} == {
        "owner@stylenest.in": "owner",
        "admin@stylenest.in": "admin",
        "agent@stylenest.in": "agent",
        "viewer@stylenest.in": "viewer",
    }
    owner = listed["owner@stylenest.in"]
    assert owner["full_name"] == "Riya Sharma"
    assert owner["last_login_at"] is not None
    assert "password" not in str(owner)


# ---- add ------------------------------------------------------------------------------------


async def test_a_new_person_needs_a_name_and_password(client: httpx.AsyncClient) -> None:
    owner = await register(client)
    response = await client.post(
        f"{API}/team", headers=bearer(owner), json={"email": "new@stylenest.in", "role": "agent"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "new_user_needs_details"


async def test_the_new_member_can_sign_in(client: httpx.AsyncClient) -> None:
    owner = await register(client)
    created = await add_member(
        client,
        owner,
        "Asha@StyleNest.in",
        "agent",
        full_name="Asha Rao",
        password="asha-first-pass",
    )
    assert created["email"] == "asha@stylenest.in"
    assert created["role"] == "agent"
    assert created["last_login_at"] is None
    signed_in = await login(client, "asha@stylenest.in", "asha-first-pass")
    assert signed_in["workspace"]["id"] == owner["workspace"]["id"]
    assert signed_in["role"] == "agent"


async def test_an_existing_account_is_added_without_touching_its_password(
    client: httpx.AsyncClient,
) -> None:
    owner = await register(client)
    await register(
        client, email="asha@elsewhere.in", workspace_name="Elsewhere", password="her-own-password"
    )

    response = await client.post(
        f"{API}/team",
        headers=bearer(owner),
        json={
            "email": "asha@elsewhere.in",
            "role": "viewer",
            "full_name": "Ignored Name",
            "password": "an-ignored-password",
        },
    )
    assert response.status_code == 201
    assert response.json()["full_name"] == "Riya Sharma"  # the existing profile wins

    signed_in = await login(
        client, "asha@elsewhere.in", "her-own-password", workspace_slug="stylenest"
    )
    assert signed_in["role"] == "viewer"


async def test_adding_the_same_person_twice_is_a_conflict(
    client: httpx.AsyncClient, team: Team
) -> None:
    response = await client.post(
        f"{API}/team",
        headers=bearer(team["owner"]),
        json={"email": "agent@stylenest.in", "role": "viewer"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_member"


async def test_an_admin_can_add_agents_and_viewers_only(
    client: httpx.AsyncClient, team: Team
) -> None:
    admin = bearer(team["admin"])
    for role, status in (("agent", 201), ("viewer", 201), ("admin", 403), ("owner", 403)):
        response = await client.post(
            f"{API}/team",
            headers=admin,
            json={
                "email": f"{role}-by-admin@stylenest.in",
                "role": role,
                "full_name": "Someone",
                "password": PASSWORD,
            },
        )
        assert response.status_code == status, role
        if status == 403:
            assert response.json()["error"]["code"] == "role_not_allowed"


async def test_an_owner_can_add_another_owner(client: httpx.AsyncClient, team: Team) -> None:
    created = await add_member(client, team["owner"], "partner@stylenest.in", "owner")
    assert created["role"] == "owner"


async def test_an_invalid_role_is_rejected(client: httpx.AsyncClient, team: Team) -> None:
    response = await client.post(
        f"{API}/team",
        headers=bearer(team["owner"]),
        json={
            "email": "x@stylenest.in",
            "role": "superuser",
            "full_name": "X",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 422


# ---- change role ----------------------------------------------------------------------------


async def change(
    client: httpx.AsyncClient, caller: dict[str, Any], membership_id: str, role: str
) -> httpx.Response:
    return await client.patch(
        f"{API}/team/{membership_id}", headers=bearer(caller), json={"role": role}
    )


async def test_an_owner_can_change_any_role(client: httpx.AsyncClient, team: Team) -> None:
    listed = await members(client, team["owner"])
    response = await change(client, team["owner"], listed["agent@stylenest.in"]["id"], "admin")
    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    assert (await members(client, team["owner"]))["agent@stylenest.in"]["role"] == "admin"


async def test_an_admin_cannot_promote_to_admin_or_touch_an_admin_or_owner(
    client: httpx.AsyncClient, team: Team
) -> None:
    listed = await members(client, team["admin"])
    admin_caller = team["admin"]
    assert (
        await change(client, admin_caller, listed["agent@stylenest.in"]["id"], "admin")
    ).status_code == 403
    assert (
        await change(client, admin_caller, listed["owner@stylenest.in"]["id"], "viewer")
    ).status_code == 403
    assert (
        await change(client, admin_caller, listed["admin@stylenest.in"]["id"], "viewer")
    ).status_code == 403
    ok = await change(client, admin_caller, listed["agent@stylenest.in"]["id"], "viewer")
    assert ok.status_code == 200


async def test_agents_and_viewers_cannot_change_roles(
    client: httpx.AsyncClient, team: Team
) -> None:
    listed = await members(client, team["owner"])
    target = listed["viewer@stylenest.in"]["id"]
    for role in ("agent", "viewer"):
        assert (await change(client, team[role], target, "agent")).status_code == 403


async def test_the_last_owner_cannot_be_demoted(client: httpx.AsyncClient, team: Team) -> None:
    listed = await members(client, team["owner"])
    response = await change(client, team["owner"], listed["owner@stylenest.in"]["id"], "admin")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_owner"


async def test_an_owner_can_step_down_when_another_owner_exists(
    client: httpx.AsyncClient, team: Team
) -> None:
    partner = await add_member(client, team["owner"], "partner@stylenest.in", "owner")
    listed = await members(client, team["owner"])
    stepped_down = await change(client, team["owner"], listed["owner@stylenest.in"]["id"], "admin")
    assert stepped_down.status_code == 200
    # Now the partner is the only owner and is protected in turn.
    partner_login = await login(client, "partner@stylenest.in")
    last = await change(client, partner_login, partner["id"], "viewer")
    assert last.status_code == 409


async def test_setting_the_same_role_is_fine(client: httpx.AsyncClient, team: Team) -> None:
    listed = await members(client, team["owner"])
    response = await change(client, team["owner"], listed["owner@stylenest.in"]["id"], "owner")
    assert response.status_code == 200


# ---- remove ---------------------------------------------------------------------------------


async def remove(
    client: httpx.AsyncClient, caller: dict[str, Any], membership_id: str
) -> httpx.Response:
    return await client.delete(f"{API}/team/{membership_id}", headers=bearer(caller))


async def test_removing_a_member_ends_their_sign_ins(client: httpx.AsyncClient, team: Team) -> None:
    listed = await members(client, team["owner"])
    assert (
        await remove(client, team["owner"], listed["agent@stylenest.in"]["id"])
    ).status_code == 204
    assert "agent@stylenest.in" not in await members(client, team["owner"])

    refresh = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": team["agent"]["refresh_token"]}
    )
    assert refresh.status_code == 401
    relogin = await client.post(
        f"{API}/auth/login", json={"email": "agent@stylenest.in", "password": PASSWORD}
    )
    assert relogin.status_code == 403  # right password, but no workspace left


async def test_a_removed_person_keeps_their_other_workspaces(client: httpx.AsyncClient) -> None:
    mine = await register(client, email="riya@one.in", workspace_name="Riya Sarees")
    other = await register(client, email="owner@two.in", workspace_name="Kurta House")
    await add_member(client, other, "riya@one.in", "agent")

    listed = await members(client, other)
    assert (await remove(client, other, listed["riya@one.in"]["id"])).status_code == 204

    assert (await client.get(f"{API}/me", headers=bearer(mine))).status_code == 200
    refreshed = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": mine["refresh_token"]}
    )
    assert refreshed.status_code == 200


async def test_an_admin_can_remove_agents_but_not_admins_or_owners(
    client: httpx.AsyncClient, team: Team
) -> None:
    listed = await members(client, team["admin"])
    assert (
        await remove(client, team["admin"], listed["owner@stylenest.in"]["id"])
    ).status_code == 403
    assert (
        await remove(client, team["admin"], listed["admin@stylenest.in"]["id"])
    ).status_code == 403
    assert (
        await remove(client, team["admin"], listed["agent@stylenest.in"]["id"])
    ).status_code == 204


async def test_the_last_owner_cannot_be_removed(client: httpx.AsyncClient, team: Team) -> None:
    listed = await members(client, team["owner"])
    response = await remove(client, team["owner"], listed["owner@stylenest.in"]["id"])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_owner"


async def test_viewers_and_agents_cannot_remove_anyone(
    client: httpx.AsyncClient, team: Team
) -> None:
    listed = await members(client, team["owner"])
    for role in ("agent", "viewer"):
        assert (
            await remove(client, team[role], listed["viewer@stylenest.in"]["id"])
        ).status_code == 403


# ---- isolation ------------------------------------------------------------------------------


async def test_a_membership_id_from_another_workspace_is_not_found(
    client: httpx.AsyncClient, team: Team
) -> None:
    outsider = await register(client, email="boss@other.in", workspace_name="Other Store")
    outsider_id = (await members(client, outsider))["boss@other.in"]["id"]

    assert (await change(client, team["owner"], outsider_id, "viewer")).status_code == 404
    assert (await remove(client, team["owner"], outsider_id)).status_code == 404
    still_there = await members(client, outsider)
    assert still_there["boss@other.in"]["role"] == "owner"


async def test_an_unknown_membership_id_is_not_found(client: httpx.AsyncClient, team: Team) -> None:
    response = await remove(client, team["owner"], str(uuid.uuid4()))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "member_not_found"
    assert (await remove(client, team["owner"], "not-a-uuid")).status_code == 422
