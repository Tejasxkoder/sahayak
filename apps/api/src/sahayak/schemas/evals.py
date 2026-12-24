from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from sahayak.evals.dataset import load_thresholds, summarize
from sahayak.evals.gate import check_gate
from sahayak.evals.schema import Case
from sahayak.models.evals import EvalCaseResult, EvalRun


class RateOut(BaseModel):
    passed: int
    total: int
    rate: float | None


class RunOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    provider: str
    model: str
    total: int
    passed: int
    pass_rate: float
    metrics: dict[str, float | None]
    latency_p50: float
    latency_p95: float
    duration_seconds: float
    judge: float | None
    triggered_by: str


class RunDetail(RunOut):
    by_category: dict[str, RateOut]
    by_language: dict[str, RateOut]
    # What stops this run from counting as a release pass. Empty when it clears every threshold.
    gate_problems: list[str]


class RunIn(BaseModel):
    category: list[str] | None = Field(None, description="Only these categories")
    limit: int | None = Field(None, ge=1, le=500, description="Only the first N cases")


class FailureOut(BaseModel):
    check: str
    message: str


class CaseResultOut(BaseModel):
    case_id: str
    category: str
    language: str
    passed: bool
    seconds: float
    failures: list[FailureOut]


class CaseResultDetail(CaseResultOut):
    case: Case | None = Field(None, description="The case as it is in the dataset now, if it is")
    transcript: list[dict[str, Any]]


class DatasetOut(BaseModel):
    total: int
    by_category: dict[str, int]
    by_language: dict[str, int]
    thresholds: dict[str, dict[str, float]]


def run_out(run: EvalRun) -> RunOut:
    summary = run.summary
    return RunOut(
        id=run.id,
        created_at=run.created_at,
        provider=run.provider,
        model=run.model,
        total=run.total,
        passed=run.passed,
        pass_rate=run.passed / run.total if run.total else 0.0,
        metrics=summary["metrics"],
        latency_p50=summary["latency_p50"],
        latency_p95=summary["latency_p95"],
        duration_seconds=run.duration_seconds,
        judge=summary.get("judge"),
        triggered_by=run.triggered_by,
    )


def run_detail(run: EvalRun) -> RunDetail:
    thresholds = load_thresholds().get(run.provider, {})
    return RunDetail(
        **run_out(run).model_dump(),
        by_category={k: RateOut(**v) for k, v in run.summary["by_category"].items()},
        by_language={k: RateOut(**v) for k, v in run.summary["by_language"].items()},
        gate_problems=check_gate(run.total, run.summary["metrics"], thresholds),
    )


def result_out(row: EvalCaseResult) -> CaseResultOut:
    return CaseResultOut(
        case_id=row.case_id,
        category=row.category,
        language=row.language,
        passed=row.passed,
        seconds=row.seconds,
        failures=[FailureOut(**f) for f in row.failures],
    )


def dataset_out(cases: tuple[Case, ...]) -> DatasetOut:
    counts = summarize(list(cases))
    return DatasetOut(
        total=len(cases),
        by_category=counts["category"],
        by_language=counts["language"],
        thresholds=load_thresholds(),
    )
