"""refund approvals: who decided, why, which conversation, and one active refund per line

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-16 13:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "uq_refunds_one_active_per_item"


def upgrade() -> None:
    with op.batch_alter_table("refunds") as batch:
        batch.add_column(sa.Column("conversation_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("decided_by", sa.String(length=160), nullable=True))
        batch.add_column(sa.Column("decision_note", sa.String(length=300), nullable=True))
        batch.create_foreign_key(
            "fk_refunds_conversation_id",
            "conversations",
            ["conversation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index(batch.f("ix_refunds_conversation_id"), ["conversation_id"])
    op.create_index(
        INDEX,
        "refunds",
        ["order_item_id"],
        unique=True,
        sqlite_where=sa.text("status != 'rejected'"),
        postgresql_where=sa.text("status != 'rejected'"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="refunds")
    with op.batch_alter_table("refunds") as batch:
        batch.drop_index(batch.f("ix_refunds_conversation_id"))
        batch.drop_constraint("fk_refunds_conversation_id", type_="foreignkey")
        batch.drop_column("decision_note")
        batch.drop_column("decided_by")
        batch.drop_column("conversation_id")
