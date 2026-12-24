import pytest
from pydantic import ValidationError

from sahayak.core.config import DEV_SECRET, Settings, to_async_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgres://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),
        ("postgresql://u:p@h:5432/db", "postgresql+asyncpg://u:p@h:5432/db"),
        ("postgresql+asyncpg://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),
        ("sqlite:///./x.db", "sqlite+aiosqlite:///./x.db"),
        ("sqlite+aiosqlite:///./x.db", "sqlite+aiosqlite:///./x.db"),
        ("sqlite+aiosqlite://", "sqlite+aiosqlite://"),
        # Neon and Supabase give libpq options that asyncpg does not understand.
        ("postgres://u:p@h/db?sslmode=require", "postgresql+asyncpg://u:p@h/db?ssl=require"),
        (
            "postgresql://u:p@h/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@h/db?ssl=require",
        ),
        ("postgresql://u:p@h/db?channel_binding=require", "postgresql+asyncpg://u:p@h/db"),
    ],
)
def test_to_async_url(raw: str, expected: str) -> None:
    assert to_async_url(raw) == expected


def make(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_defaults_work_without_any_setup() -> None:
    settings = make()
    assert settings.env == "dev"
    assert settings.async_database_url.startswith("sqlite+aiosqlite://")
    assert settings.json_logs is False


def test_json_logs_outside_dev_unless_overridden() -> None:
    assert make(env="test").json_logs is True
    assert make(env="dev", log_json=True).json_logs is True
    assert make(env="test", log_json=False).json_logs is False


def test_cors_origins_come_from_a_comma_separated_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAHAYAK_CORS_ORIGINS", "http://a.test, http://b.test ,")
    assert make().cors_origins == ["http://a.test", "http://b.test"]


def test_prod_refuses_the_development_secret() -> None:
    with pytest.raises(ValidationError, match="SAHAYAK_SECRET_KEY"):
        make(env="prod")
    with pytest.raises(ValidationError, match="SAHAYAK_SECRET_KEY"):
        make(env="prod", secret_key="too-short")


def test_prod_accepts_a_real_secret() -> None:
    assert make(env="prod", secret_key="x" * 48).env == "prod"


def test_an_empty_secret_falls_back_to_the_dev_default_outside_prod() -> None:
    assert make(secret_key="").secret_key == DEV_SECRET
    with pytest.raises(ValidationError):
        make(env="prod", secret_key="")
