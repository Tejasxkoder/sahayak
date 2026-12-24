"""Evaluation runs: keeping them, reading them back and starting one from the API."""

from __future__ import annotations

import asyncio
import uuid
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sahayak.core.errors import Conflict, NotFound, Unprocessable
from sahayak.evals.dataset import load_cases
from sahayak.evals.schema import Case
from sahayak.models import Workspace
from sahayak.models.evals import EvalCaseResult, EvalRun
from sahayak.services import audit
from sahayak.services.audit import Actor

if TYPE_CHECKING:
    from sahayak.evals.report import Report
    from sahayak.evals.runner import Outcome

TOOL_RESULT_LIMIT = 4000  # characters kept of one tool result; help-article passages are long

# One run at a time per server process: a run is CPU work on this machine, and two at once
# would only make both slow. Another process or server instance is not covered.
_running = asyncio.Lock()


@lru_cache(maxsize=1)
def dataset() -> tuple[Case, ...]:
    """The shipped cases. The file only changes with a release, so it is read once."""
    return tuple(load_cases())


def _compact(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for message in messages:
        item: dict[str, Any] = {"role": message["role"], "content": message.get("content")}
        if item["role"] == "tool" and item["content"]:
            item["content"] = item["content"][:TOOL_RESULT_LIMIT]
            item["tool_name"] = message.get("tool_name")
        if message.get("tool_calls"):
            item["tool_calls"] = [
                {"name": c["name"], "arguments": c.get("arguments")} for c in message["tool_calls"]
            ]
        kept.append(item)
    return kept


async def save_run(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    report: Report,
    outcomes: list[Outcome],
    *,
    triggered_by: str,
) -> EvalRun:
    summary = report.to_dict()
    summary.pop("failed")  # each failure is kept with its own case below
    run = EvalRun(
        workspace_id=workspace_id,
        provider=report.provider,
        model=report.model,
        total=report.total,
        passed=report.passed,
        duration_seconds=report.seconds,
        triggered_by=triggered_by,
        summary=summary,
    )
    session.add(run)
    await session.flush()
    session.add_all(
        EvalCaseResult(
            run_id=run.id,
            case_id=o.case.id,
            category=o.case.category,
            language=o.case.language,
            passed=o.passed,
            seconds=round(o.transcript.seconds, 3),
            failures=[{"check": f.check, "message": f.message} for f in o.failures],
            transcript=_compact(o.transcript.messages),
        )
        for o in outcomes
    )
    await session.flush()
    return run


async def list_runs(
    session: AsyncSession, workspace_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[list[EvalRun], int]:
    where = EvalRun.workspace_id == workspace_id
    total = await session.scalar(select(func.count()).select_from(EvalRun).where(where)) or 0
    rows = await session.scalars(
        select(EvalRun).where(where).order_by(EvalRun.created_at.desc()).limit(limit).offset(offset)
    )
    return list(rows), total


async def get_run(session: AsyncSession, workspace_id: uuid.UUID, run_id: uuid.UUID) -> EvalRun:
    run = await session.get(EvalRun, run_id)
    if run is None or run.workspace_id != workspace_id:
        raise NotFound("Evaluation run not found", code="eval_run_not_found")
    return run


async def list_results(
    session: AsyncSession,
    run: EvalRun,
    *,
    passed: bool | None,
    category: str | None,
    limit: int,
    offset: int,
) -> tuple[list[EvalCaseResult], int]:
    where = [EvalCaseResult.run_id == run.id]
    if passed is not None:
        where.append(EvalCaseResult.passed == passed)
    if category:
        where.append(EvalCaseResult.category == category)
    total = (
        await session.scalar(select(func.count()).select_from(EvalCaseResult).where(*where)) or 0
    )
    rows = await session.scalars(
        select(EvalCaseResult)
        .where(*where)
        .order_by(EvalCaseResult.category, EvalCaseResult.case_id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


async def get_result(session: AsyncSession, run: EvalRun, case_id: str) -> EvalCaseResult:
    result = await session.scalar(
        select(EvalCaseResult).where(
            EvalCaseResult.run_id == run.id, EvalCaseResult.case_id == case_id
        )
    )
    if result is None:
        raise NotFound("That case is not part of this run", code="eval_case_not_found")
    return result


async def run_now(
    session: AsyncSession,
    workspace: Workspace,
    actor: Actor,
    *,
    categories: list[str] | None,
    limit: int | None,
) -> EvalRun:
    """Run the cases against the built-in mock model and keep the result.

    Only the mock model runs from here. A live run spends the team's free API quota, so it stays
    a command someone chooses to type.
    """
    # Imported here because the harness starts the app, and the app imports this module.
    from sahayak.evals.execute import evaluate

    cases = [c for c in dataset() if not categories or c.category in categories]
    if limit:
        cases = cases[:limit]
    if not cases:
        raise Unprocessable("No evaluation cases match that filter", code="no_eval_cases")
    if _running.locked():
        raise Conflict("An evaluation run is already in progress", code="eval_running")
    async with _running:
        report, outcomes = await evaluate(cases, provider="mock")
    run = await save_run(session, workspace.id, report, outcomes, triggered_by=actor.label)
    audit.record(
        session,
        workspace.id,
        actor,
        "evals.run",
        f"{actor.label} ran {report.total} evaluation cases: {report.passed} passed",
        target_type="eval_run",
        target_id=run.id,
        details={"provider": report.provider, "total": report.total, "passed": report.passed},
    )
    return run
