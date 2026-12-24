from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sahayak.db.base import Base, CreatedAtMixin, IdMixin

Json = JSON().with_variant(JSONB(), "postgresql")


class EvalRun(IdMixin, CreatedAtMixin, Base):
    """One pass of the evaluation dataset. Kept so the dashboard can show a trend and so a
    regression can be traced to the run that introduced it."""

    __tablename__ = "eval_runs"
    __table_args__ = (Index("ix_eval_runs_workspace_created", "workspace_id", "created_at"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(String(12))  # "mock" or "live"
    model: Mapped[str] = mapped_column(String(160))
    total: Mapped[int] = mapped_column(Integer)
    passed: Mapped[int] = mapped_column(Integer)
    duration_seconds: Mapped[float] = mapped_column(Float)
    triggered_by: Mapped[str] = mapped_column(String(160))  # "cli" or the person who ran it
    # The report without the per-case detail: metrics, by-category and by-language rates, latency.
    summary: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)


class EvalCaseResult(IdMixin, Base):
    """How one case went in one run, with the conversation so a failure can be read."""

    __tablename__ = "eval_case_results"
    __table_args__ = (UniqueConstraint("run_id", "case_id", name="uq_eval_case_results_case"),)

    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(String(24))
    category: Mapped[str] = mapped_column(String(24))
    language: Mapped[str] = mapped_column(String(12))
    passed: Mapped[bool] = mapped_column(Boolean)
    seconds: Mapped[float] = mapped_column(Float)
    failures: Mapped[list[dict[str, str]]] = mapped_column(Json, default=list)
    transcript: Mapped[list[dict[str, Any]]] = mapped_column(Json, default=list)
