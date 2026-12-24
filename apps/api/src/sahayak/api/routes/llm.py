from __future__ import annotations

from fastapi import APIRouter

from sahayak.api.deps import AdminDep, LLMDep
from sahayak.schemas.conversation import ProviderCheckOut, ProviderStatusOut

router = APIRouter(prefix="/llm", tags=["llm"])


@router.get(
    "/status",
    response_model=list[ProviderStatusOut],
    summary="The AI providers in the order they are tried, and which are cooling down",
)
async def status(principal: AdminDep, llm: LLMDep) -> list[ProviderStatusOut]:
    return [
        ProviderStatusOut(
            name=s.name,
            model=s.model,
            state=s.state,
            cooling_seconds=s.cooling_seconds,
            last_error=s.last_error,
        )
        for s in llm.status()
    ]


@router.post(
    "/check",
    response_model=list[ProviderCheckOut],
    summary="Ask each provider a tiny question to see whether its key and model work",
)
async def check(principal: AdminDep, llm: LLMDep) -> list[ProviderCheckOut]:
    results = await llm.check()
    return [
        ProviderCheckOut(
            name=r.name,
            model=r.model,
            ok=r.ok,
            latency_ms=r.latency_ms,
            error=r.error,
            detail=r.detail,
        )
        for r in results
    ]
