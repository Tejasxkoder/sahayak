"""The migrations, not create_all, are what production runs, so they get their own checks."""

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

import sahayak.models  # noqa: F401
from sahayak.db.base import Base

API_ROOT = Path(__file__).resolve().parents[1]
TABLES = {
    "users",
    "knowledge_documents",
    "knowledge_chunks",
    "eval_runs",
    "eval_case_results",
    "voice_usage",
    "api_keys",
    "webhook_endpoints",
    "webhook_deliveries",
    "workspaces",
    "memberships",
    "refresh_tokens",
    "customers",
    "products",
    "orders",
    "order_items",
    "refunds",
    "audit_events",
    "conversations",
    "messages",
}


def alembic_config(database: Path) -> Config:
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(API_ROOT / "migrations"))
    config.attributes["url"] = f"sqlite+aiosqlite:///{database}"
    config.attributes["skip_logging"] = True
    return config


def table_names(database: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{database}")
    try:
        return set(inspect(engine).get_table_names()) - {"alembic_version"}
    finally:
        engine.dispose()


def test_upgrade_creates_every_table(tmp_path: Path) -> None:
    database = tmp_path / "migrated.db"
    command.upgrade(alembic_config(database), "head")
    assert table_names(database) == TABLES


def test_migrations_match_the_models(tmp_path: Path) -> None:
    """Fails when a model changed and nobody wrote the migration for it."""
    database = tmp_path / "migrated.db"
    command.upgrade(alembic_config(database), "head")
    engine = create_engine(f"sqlite:///{database}")
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            assert compare_metadata(context, Base.metadata) == []
    finally:
        engine.dispose()


def test_downgrade_removes_everything(tmp_path: Path) -> None:
    database = tmp_path / "migrated.db"
    config = alembic_config(database)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    assert table_names(database) == set()


def test_downgrade_one_step_keeps_the_accounts_schema(tmp_path: Path) -> None:
    database = tmp_path / "migrated.db"
    config = alembic_config(database)
    command.upgrade(config, "head")
    command.downgrade(config, "0001")
    assert table_names(database) == {"users", "workspaces", "memberships", "refresh_tokens"}


def test_downgrade_one_step_removes_only_the_conversations(tmp_path: Path) -> None:
    database = tmp_path / "migrated.db"
    config = alembic_config(database)
    command.upgrade(config, "head")
    command.downgrade(config, "0002")
    assert table_names(database) == TABLES - {
        "conversations",
        "messages",
        "knowledge_documents",
        "knowledge_chunks",
        "eval_runs",
        "eval_case_results",
        "voice_usage",
        "api_keys",
        "webhook_endpoints",
        "webhook_deliveries",
    }
    command.upgrade(config, "head")
    assert table_names(database) == TABLES


def test_upgrade_can_run_twice(tmp_path: Path) -> None:
    database = tmp_path / "migrated.db"
    config = alembic_config(database)
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    assert table_names(database) == TABLES
