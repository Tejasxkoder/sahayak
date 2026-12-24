import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.security import create_access_token, hash_refresh_token
from sahayak.models import RefreshToken, Role, User
from support import API, PASSWORD, add_member, bearer, login, register

Sessions = async_sessionmaker[AsyncSession]


# ---- register -------------------------------------------------------------------------------


async def test_register_creates_a_workspace_and_an_owner(client: httpx.AsyncClient) -> None:
    response = await client.post(
        f"{API}/auth/register",
        json={
            "workspace_name": "  StyleNest  ",
            "full_name": "Riya Sharma",
            "email": "Owner@StyleNest.in",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "owner"
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 15 * 60
    assert body["user"]["email"] == "owner@stylenest.in"
    workspace = body["workspace"]
    assert workspace["name"] == "StyleNest"
    assert workspace["slug"] == "stylenest"
    assert workspace["currency"] == "INR"
    assert workspace["auto_approve_limit_minor"] == 200_000
    assert workspace["return_window_days"] == 10
    assert "password" not in response.text


async def test_the_password_and_refresh_token_are_stored_hashed(
    client: httpx.AsyncClient, sessionmaker: Sessions
) -> None:
    tokens = await register(client)
    async with sessionmaker() as session:
        user = await session.scalar(select(User))
        stored = await session.scalar(select(RefreshToken))
    assert user is not None and stored is not None
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash
    assert stored.token_hash == hash_refresh_token(tokens["refresh_token"])
    assert tokens["refresh_token"] not in stored.token_hash


async def test_register_rejects_a_taken_email_in_any_case(client: httpx.AsyncClient) -> None:
    await register(client)
    response = await client.post(
        f"{API}/auth/register",
        json={
            "workspace_name": "Other",
            "full_name": "Someone",
            "email": "OWNER@stylenest.IN",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


async def test_workspaces_with_the_same_name_get_different_slugs(
    client: httpx.AsyncClient,
) -> None:
    first = await register(client, email="a@one.in")
    second = await register(client, email="b@two.in")
    assert first["workspace"]["slug"] == "stylenest"
    assert second["workspace"]["slug"].startswith("stylenest-")
    assert first["workspace"]["id"] != second["workspace"]["id"]


@pytest.mark.parametrize(
    "override",
    [
        {"password": "short"},
        {"password": "x" * 129},
        {"email": "not-an-email"},
        {"workspace_name": " "},
        {"full_name": ""},
    ],
)
async def test_register_validates_its_input(
    client: httpx.AsyncClient, override: dict[str, Any]
) -> None:
    body = {
        "workspace_name": "StyleNest",
        "full_name": "Riya",
        "email": "owner@stylenest.in",
        "password": PASSWORD,
    } | override
    response = await client.post(f"{API}/auth/register", json=body)
    assert response.status_code == 422


# ---- login ----------------------------------------------------------------------------------


async def test_login(client: httpx.AsyncClient) -> None:
    await register(client)
    response = await client.post(
        f"{API}/auth/login", json={"email": "Owner@StyleNest.in", "password": PASSWORD}
    )
    assert response.status_code == 200
    assert response.json()["role"] == "owner"


async def test_login_does_not_reveal_whether_the_email_exists(client: httpx.AsyncClient) -> None:
    await register(client)
    wrong_password = await client.post(
        f"{API}/auth/login", json={"email": "owner@stylenest.in", "password": "wrong-password"}
    )
    unknown_email = await client.post(
        f"{API}/auth/login", json={"email": "nobody@stylenest.in", "password": PASSWORD}
    )
    assert wrong_password.status_code == unknown_email.status_code == 401
    one, other = wrong_password.json()["error"], unknown_email.json()["error"]
    assert one["code"] == other["code"] == "invalid_credentials"
    assert one["message"] == other["message"]
    assert wrong_password.headers["WWW-Authenticate"] == "Bearer"


async def test_a_deactivated_user_cannot_log_in(
    client: httpx.AsyncClient, sessionmaker: Sessions
) -> None:
    await register(client)
    async with sessionmaker() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()
    response = await client.post(
        f"{API}/auth/login", json={"email": "owner@stylenest.in", "password": PASSWORD}
    )
    assert response.status_code == 401


async def test_login_picks_the_workspace_by_slug(client: httpx.AsyncClient) -> None:
    mine = await register(client, email="riya@one.in", workspace_name="Riya Sarees")
    other = await register(client, email="owner@two.in", workspace_name="Kurta House")
    await add_member(client, other, "riya@one.in", "agent")

    default = await login(client, "riya@one.in")
    assert default["workspace"]["id"] == mine["workspace"]["id"]  # the first one she joined
    assert default["role"] == "owner"

    chosen = await login(client, "riya@one.in", workspace_slug="kurta-house")
    assert chosen["workspace"]["id"] == other["workspace"]["id"]
    assert chosen["role"] == "agent"

    response = await client.post(
        f"{API}/auth/login",
        json={"email": "riya@one.in", "password": PASSWORD, "workspace_slug": "nope"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "no_workspace"


# ---- access tokens --------------------------------------------------------------------------


async def test_me(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    response = await client.get(f"{API}/me", headers=bearer(tokens))
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "owner@stylenest.in"
    assert body["workspace"]["slug"] == "stylenest"
    assert body["role"] == "owner"


async def test_a_missing_token_is_401_with_a_challenge(client: httpx.AsyncClient) -> None:
    response = await client.get(f"{API}/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_token"
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_other_authorization_schemes_count_as_missing(client: httpx.AsyncClient) -> None:
    response = await client.get(f"{API}/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_token"


async def test_a_garbage_token_is_invalid(client: httpx.AsyncClient) -> None:
    response = await client.get(f"{API}/me", headers={"Authorization": "Bearer abc.def.ghi"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


async def test_an_expired_token_says_so_so_clients_know_to_refresh(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    tokens = await register(client)
    token, _ = create_access_token(
        settings,
        user_id=uuid.UUID(tokens["user"]["id"]),
        workspace_id=uuid.UUID(tokens["workspace"]["id"]),
        role=Role.owner,
        now=utcnow() - timedelta(hours=1),
    )
    response = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_expired"


async def test_a_validly_signed_token_for_nobody_is_rejected(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    token, _ = create_access_token(
        settings, user_id=uuid.uuid4(), workspace_id=uuid.uuid4(), role=Role.owner
    )
    response = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


async def test_deactivating_a_user_cuts_off_their_existing_token(
    client: httpx.AsyncClient, sessionmaker: Sessions
) -> None:
    tokens = await register(client)
    async with sessionmaker() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()
    response = await client.get(f"{API}/me", headers=bearer(tokens))
    assert response.status_code == 401


# ---- refresh tokens -------------------------------------------------------------------------


async def refresh(client: httpx.AsyncClient, token: str) -> httpx.Response:
    return await client.post(f"{API}/auth/refresh", json={"refresh_token": token})


async def test_refresh_returns_a_new_pair(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    response = await refresh(client, tokens["refresh_token"])
    assert response.status_code == 200
    renewed = response.json()
    assert renewed["refresh_token"] != tokens["refresh_token"]
    assert renewed["access_token"] != tokens["access_token"]
    me = await client.get(f"{API}/me", headers=bearer(renewed))
    assert me.status_code == 200


async def test_a_refresh_token_works_only_once(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    first = await refresh(client, tokens["refresh_token"])
    assert first.status_code == 200
    again = await refresh(client, tokens["refresh_token"])
    assert again.status_code == 401
    assert again.json()["error"]["code"] == "invalid_refresh"


async def test_replaying_an_old_refresh_token_revokes_the_whole_chain(
    client: httpx.AsyncClient,
) -> None:
    """If a stolen token is replayed, the thief and the real owner both lose the session."""
    tokens = await register(client)
    newest = (await refresh(client, tokens["refresh_token"])).json()
    assert (await refresh(client, tokens["refresh_token"])).status_code == 401  # the replay
    assert (await refresh(client, newest["refresh_token"])).status_code == 401  # collateral


async def test_other_sign_ins_survive_a_replay(client: httpx.AsyncClient) -> None:
    await register(client)
    laptop = await login(client, "owner@stylenest.in")
    phone = await login(client, "owner@stylenest.in")
    await refresh(client, laptop["refresh_token"])
    assert (await refresh(client, laptop["refresh_token"])).status_code == 401
    assert (await refresh(client, phone["refresh_token"])).status_code == 200


async def test_unknown_and_malformed_refresh_tokens(client: httpx.AsyncClient) -> None:
    assert (await refresh(client, "x" * 64)).status_code == 401
    assert (await refresh(client, "short")).status_code == 422


async def test_an_expired_refresh_token_is_rejected(
    client: httpx.AsyncClient, sessionmaker: Sessions
) -> None:
    tokens = await register(client)
    async with sessionmaker() as session:
        await session.execute(update(RefreshToken).values(expires_at=utcnow() - timedelta(days=1)))
        await session.commit()
    assert (await refresh(client, tokens["refresh_token"])).status_code == 401


async def test_refresh_fails_for_a_deactivated_user(
    client: httpx.AsyncClient, sessionmaker: Sessions
) -> None:
    tokens = await register(client)
    async with sessionmaker() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()
    assert (await refresh(client, tokens["refresh_token"])).status_code == 401


# ---- logout and password change -------------------------------------------------------------


async def test_logout_ends_the_sign_in(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    response = await client.post(
        f"{API}/auth/logout", json={"refresh_token": tokens["refresh_token"]}
    )
    assert response.status_code == 204
    assert (await refresh(client, tokens["refresh_token"])).status_code == 401


async def test_logout_is_harmless_to_repeat_and_ignores_unknown_tokens(
    client: httpx.AsyncClient,
) -> None:
    tokens = await register(client)
    for token in (tokens["refresh_token"], tokens["refresh_token"], "z" * 64):
        response = await client.post(f"{API}/auth/logout", json={"refresh_token": token})
        assert response.status_code == 204


async def test_changing_the_password_signs_out_every_device(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    other_device = await login(client, "owner@stylenest.in")

    response = await client.post(
        f"{API}/auth/password",
        headers=bearer(tokens),
        json={"current_password": PASSWORD, "new_password": "a brand new password"},
    )
    assert response.status_code == 204

    assert (await refresh(client, tokens["refresh_token"])).status_code == 401
    assert (await refresh(client, other_device["refresh_token"])).status_code == 401
    old = await client.post(
        f"{API}/auth/login", json={"email": "owner@stylenest.in", "password": PASSWORD}
    )
    assert old.status_code == 401
    assert (await login(client, "owner@stylenest.in", "a brand new password"))["role"] == "owner"


async def test_changing_the_password_needs_the_current_one(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    response = await client.post(
        f"{API}/auth/password",
        headers=bearer(tokens),
        json={"current_password": "not my password", "new_password": "a brand new password"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_password"
    assert (await refresh(client, tokens["refresh_token"])).status_code == 200


async def test_the_new_password_must_be_long_enough(client: httpx.AsyncClient) -> None:
    tokens = await register(client)
    response = await client.post(
        f"{API}/auth/password",
        headers=bearer(tokens),
        json={"current_password": PASSWORD, "new_password": "pw-s3cr3t"},
    )
    assert response.status_code == 422
    assert "pw-s3cr3t" not in response.text
