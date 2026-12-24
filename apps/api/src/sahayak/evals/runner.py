"""Run cases through the agent and grade what happened."""

from __future__ import annotations

import asyncio
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from sahayak.core.config import Settings
from sahayak.evals.environment import API, CaseEnvironment, build_template
from sahayak.evals.graders import Failure, Graded, Transcript, grade, tool_stats
from sahayak.evals.schema import Case
from sahayak.knowledge import Embedder
from sahayak.llm import FallbackLLM


@dataclass(slots=True)
class Outcome:
    case: Case
    transcript: Transcript
    graded: Graded
    tool_calls: int
    tool_errors: int

    @property
    def passed(self) -> bool:
        return not self.graded.failures

    @property
    def failures(self) -> list[Failure]:
        return self.graded.failures


async def _converse(env: CaseEnvironment, case: Case) -> Transcript:
    transcript = Transcript(case)
    started = time.perf_counter()
    try:
        created = await env.client.post(f"{API}/conversations", headers=env.auth, json={})
        created.raise_for_status()
        conversation_id = created.json()["id"]
        for turn in case.turns:
            sent = await env.client.post(
                f"{API}/conversations/{conversation_id}/messages",
                headers=env.auth,
                json={"text": turn.say},
            )
            if sent.status_code != 200:
                body = (
                    sent.json().get("error", {})
                    if sent.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                transcript.error = (
                    f"{sent.status_code} {body.get('code', '')} {body.get('message', '')}".strip()
                )
                break
        detail = await env.client.get(f"{API}/conversations/{conversation_id}", headers=env.auth)
        detail.raise_for_status()
        transcript.conversation = detail.json()
        transcript.messages = transcript.conversation.pop("messages")
        refunds = await env.client.get(f"{API}/refunds", headers=env.auth, params={"limit": 100})
        refunds.raise_for_status()
        transcript.refunds = refunds.json()["items"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        transcript.error = transcript.error or f"{type(exc).__name__}: {exc}"[:300]
    transcript.seconds = round(time.perf_counter() - started, 3)
    return transcript


async def run_case(
    case: Case,
    *,
    settings: Settings,
    llm: FallbackLLM,
    embedder: Embedder,
    template: Path,
    workdir: Path,
) -> Outcome:
    async with CaseEnvironment(settings, llm, embedder, template, workdir, case.id) as env:
        transcript = await _converse(env, case)
    calls, errors = tool_stats(transcript)
    return Outcome(case, transcript, grade(transcript), calls, errors)


async def run_cases(
    cases: list[Case],
    *,
    settings: Settings,
    llm: FallbackLLM,
    embedder: Embedder,
    concurrency: int = 8,
    progress: Callable[[int, int, Outcome], None] | None = None,
) -> list[Outcome]:
    """Outcomes in the order of the cases. Needs no network except what the model needs."""
    with tempfile.TemporaryDirectory(prefix="sahayak-evals-") as tmp:
        workdir = Path(tmp)
        template = workdir / "template.db"
        await build_template(settings, llm, embedder, template)
        gate = asyncio.Semaphore(max(1, concurrency))
        done = 0

        async def one(case: Case) -> Outcome:
            nonlocal done
            async with gate:
                outcome = await run_case(
                    case,
                    settings=settings,
                    llm=llm,
                    embedder=embedder,
                    template=template,
                    workdir=workdir,
                )
            done += 1
            if progress:
                progress(done, len(cases), outcome)
            return outcome

        return list(await asyncio.gather(*(one(c) for c in cases)))
