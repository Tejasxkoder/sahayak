"""One place that turns "these cases, this provider" into a report. The command line and the
``POST /evals/runs`` endpoint both call it, so they cannot drift apart."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

import httpx

from sahayak.core.config import Settings, get_settings
from sahayak.evals.judge import judge_outcomes
from sahayak.evals.report import Report, build_report
from sahayak.evals.runner import Outcome, run_cases
from sahayak.evals.schema import Case
from sahayak.knowledge.embedder import build_embedder
from sahayak.llm.factory import build_llm

Provider = Literal["mock", "live"]


class NoModelConfigured(Exception):
    """A live run was asked for but no API key is set."""


def settings_for(provider: Provider) -> Settings:
    """``mock`` ignores .env on purpose: its numbers must not depend on whose machine it is."""
    if provider == "mock":
        return Settings(_env_file=None, llm_providers=["mock"], embeddings_provider="local")
    return get_settings()


async def evaluate(
    cases: list[Case],
    *,
    provider: Provider,
    concurrency: int | None = None,
    judge: bool = False,
    progress: Callable[[int, int, Outcome], None] | None = None,
) -> tuple[Report, list[Outcome]]:
    settings = settings_for(provider)
    async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds + 10) as http:
        llm = build_llm(settings, http)
        if not llm.provider_names:
            raise NoModelConfigured("no API key is set, see .env.example")
        embedder = build_embedder(settings, http)
        started = time.perf_counter()
        outcomes = await run_cases(
            cases,
            settings=settings,
            llm=llm,
            embedder=embedder,
            # Free API tiers answer a few requests a second at most, so live runs go slowly.
            concurrency=concurrency or (8 if provider == "mock" else 2),
            progress=progress,
        )
        seconds = time.perf_counter() - started
        scores = await judge_outcomes(llm, outcomes) if judge and provider == "live" else {}
        report = build_report(
            outcomes,
            provider=provider,
            model="mock" if provider == "mock" else ", ".join(llm.provider_names),
            seconds=seconds,
            judge_scores=scores,
        )
    return report, outcomes
