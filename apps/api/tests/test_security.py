import uuid
from datetime import timedelta

import jwt
import pytest

from sahayak.core.clock import utcnow
from sahayak.core.config import Settings
from sahayak.core.security import (
    ISSUER,
    PasswordService,
    TokenError,
    TokenExpired,
    create_access_token,
    decode_access_token,
    hash_refresh_token,
    new_refresh_token,
)
from sahayak.models import Role


@pytest.fixture
def passwords() -> PasswordService:
    return PasswordService(fast=True)


async def test_password_hash_verifies_and_is_salted(passwords: PasswordService) -> None:
    first = await passwords.hash("correct horse battery")
    second = await passwords.hash("correct horse battery")
    assert first.startswith("$argon2id$")
    assert first != second
    assert await passwords.verify("correct horse battery", first)


async def test_wrong_and_garbage_hashes_do_not_verify(passwords: PasswordService) -> None:
    good = await passwords.hash("correct horse battery")
    assert not await passwords.verify("wrong", good)
    assert not await passwords.verify("correct horse battery", "not-a-hash")
    assert not await passwords.verify("correct horse battery", "")


def test_old_parameters_are_flagged_for_rehash(passwords: PasswordService) -> None:
    strong = PasswordService(fast=False)
    weak_hash = passwords._hasher.hash("x")
    assert strong.needs_rehash(weak_hash)
    assert not passwords.needs_rehash(weak_hash)


def test_access_token_round_trip(settings: Settings) -> None:
    user_id, workspace_id = uuid.uuid4(), uuid.uuid4()
    token, expires_at = create_access_token(
        settings, user_id=user_id, workspace_id=workspace_id, role=Role.agent
    )
    claims = decode_access_token(settings, token)
    assert claims.user_id == user_id
    assert claims.workspace_id == workspace_id
    assert claims.role is Role.agent
    assert claims.expires_at == expires_at.replace(microsecond=0)
    assert expires_at - utcnow() <= timedelta(minutes=settings.access_token_minutes)


def test_each_token_has_its_own_id(settings: Settings) -> None:
    args = {"user_id": uuid.uuid4(), "workspace_id": uuid.uuid4(), "role": Role.viewer}
    first, _ = create_access_token(settings, **args)
    second, _ = create_access_token(settings, **args)
    assert (
        decode_access_token(settings, first).token_id
        != decode_access_token(settings, second).token_id
    )


def test_expired_token_is_reported_as_expired(settings: Settings) -> None:
    token, _ = create_access_token(
        settings,
        user_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        role=Role.owner,
        now=utcnow() - timedelta(hours=1),
    )
    with pytest.raises(TokenExpired):
        decode_access_token(settings, token)


def test_token_signed_with_another_secret_is_rejected(settings: Settings) -> None:
    token, _ = create_access_token(
        settings, user_id=uuid.uuid4(), workspace_id=uuid.uuid4(), role=Role.owner
    )
    other = settings.model_copy(update={"secret_key": "another-secret-that-is-long-enough-012345"})
    with pytest.raises(TokenError):
        decode_access_token(other, token)


def test_tampered_token_is_rejected(settings: Settings) -> None:
    token, _ = create_access_token(
        settings, user_id=uuid.uuid4(), workspace_id=uuid.uuid4(), role=Role.viewer
    )
    head, body, signature = token.split(".")
    with pytest.raises(TokenError):
        decode_access_token(settings, f"{head}.{body}x.{signature}")
    with pytest.raises(TokenError):
        decode_access_token(settings, "not-a-jwt")


def _payload(**overrides: object) -> dict[str, object]:
    now = utcnow()
    payload: dict[str, object] = {
        "iss": ISSUER,
        "typ": "access",
        "sub": str(uuid.uuid4()),
        "wid": str(uuid.uuid4()),
        "role": "owner",
        "jti": "abc",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    payload.update(overrides)
    return {key: value for key, value in payload.items() if value is not None}


@pytest.mark.parametrize(
    "override",
    [
        {"typ": "refresh"},
        {"iss": "someone-else"},
        {"wid": None},
        {"sub": "not-a-uuid"},
        {"role": "superuser"},
        {"jti": None},
    ],
)
def test_tokens_with_wrong_or_missing_claims_are_rejected(
    settings: Settings, override: dict[str, object]
) -> None:
    token = jwt.encode(_payload(**override), settings.secret_key, algorithm="HS256")
    with pytest.raises(TokenError):
        decode_access_token(settings, token)


def test_unsigned_token_is_rejected(settings: Settings) -> None:
    token = jwt.encode(_payload(), key="", algorithm="none")
    with pytest.raises(TokenError):
        decode_access_token(settings, token)


def test_refresh_tokens_are_random_and_hashed() -> None:
    first, second = new_refresh_token(), new_refresh_token()
    assert first != second
    assert len(first) >= 48
    digest = hash_refresh_token(first)
    assert digest == hash_refresh_token(first)
    assert len(digest) == 64
    assert first not in digest
