"""who took a conversation over, and when it was resolved

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from sahayak.db.types import UTCDateTime

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("handled_by", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("resolved_at", UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.drop_column("resolved_at")
        batch.drop_column("handled_by")
