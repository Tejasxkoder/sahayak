from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, status

from sahayak.api.deps import AdminDep, SessionDep, ViewerDep
from sahayak.core.errors import NotFound
from sahayak.evals.schema import Case
from sahayak.schemas.evals import (
    CaseResultDetail,
    CaseResultOut,
    DatasetOut,
    RunDetail,
    RunIn,
    RunOut,
    dataset_out,
    result_out,
    run_detail,
    run_out,
)
from sahayak.schemas.page import Page
from sahayak.services import evals as service
from sahayak.services.workspace import get_workspace

router = APIRouter(prefix="/evals", tags=["evals"])


@router.get("/dataset", response_model=DatasetOut, summary="What the evaluation dataset holds")
async def read_dataset(_: ViewerDep) -> DatasetOut:
    return dataset_out(service.dataset())


@router.get("/dataset/cases", response_model=Page[Case], summary="The evaluation cases, filtered")
async def list_cases(
    _: ViewerDep,
    category: str | None = None,
    language: str | None = None,
    q: str | None = Query(None, max_length=80, description="Case id or customer message contains"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[Case]:
    needle = q.lower() if q else None
    matching = [
        c
        for c in service.dataset()
        if (not category or c.category == category)
        and (not language or c.language == language)
        and (not needle or needle in c.id or any(needle in t.say.lower() for t in c.turns))
    ]
    return Page(
        items=matching[offset : offset + limit], total=len(matching), limit=limit, offset=offset
    )


@router.get("/dataset/cases/{case_id}", response_model=Case, summary="One evaluation case")
async def read_case(case_id: str, _: ViewerDep) -> Case:
    for case in service.dataset():
        if case.id == case_id:
            return case
    raise NotFound("Evaluation case not found", code="eval_case_not_found")


@router.get("/runs", response_model=Page[RunOut], summary="Evaluation runs, newest first")
async def list_runs(
    principal: ViewerDep,
    session: SessionDep,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page[RunOut]:
    rows, total = await service.list_runs(
        session, principal.workspace_id, limit=limit, offset=offset
    )
    return Page(items=[run_out(r) for r in rows], total=total, limit=limit, offset=offset)


@router.post(
    "/runs",
    response_model=RunDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Run the cases against the built-in mock model and keep the result",
)
async def start_run(body: RunIn, principal: AdminDep, session: SessionDep) -> RunDetail:
    """Takes a few seconds per fifty cases and answers when it is done. One run at a time."""
    workspace = await get_workspace(session, principal.workspace_id)
    run = await service.run_now(
        session, workspace, principal.actor, categories=body.category, limit=body.limit
    )
    await session.commit()
    return run_detail(run)


@router.get("/runs/{run_id}", response_model=RunDetail, summary="One run with its rates")
async def read_run(run_id: uuid.UUID, principal: ViewerDep, session: SessionDep) -> RunDetail:
    return run_detail(await service.get_run(session, principal.workspace_id, run_id))


@router.get(
    "/runs/{run_id}/cases",
    response_model=Page[CaseResultOut],
    summary="How each case went in a run",
)
async def list_results(
    run_id: uuid.UUID,
    principal: ViewerDep,
    session: SessionDep,
    passed: bool | None = None,
    category: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> Page[CaseResultOut]:
    run = await service.get_run(session, principal.workspace_id, run_id)
    rows, total = await service.list_results(
        session, run, passed=passed, category=category, limit=limit, offset=offset
    )
    return Page(items=[result_out(r) for r in rows], total=total, limit=limit, offset=offset)


@router.get(
    "/runs/{run_id}/cases/{case_id}",
    response_model=CaseResultDetail,
    summary="One case in a run, with the whole conversation",
)
async def read_result(
    run_id: uuid.UUID, case_id: str, principal: ViewerDep, session: SessionDep
) -> CaseResultDetail:
    run = await service.get_run(session, principal.workspace_id, run_id)
    row = await service.get_result(session, run, case_id)
    case = next((c for c in service.dataset() if c.id == case_id), None)
    return CaseResultDetail(**result_out(row).model_dump(), case=case, transcript=row.transcript)
