"""Optional second opinion from a model. Live runs only, and never part of the gate.

Code checks (``graders.py``) decide pass or fail. The judge scores what code cannot: whether
the reply was helpful, polite and in the customer's language. A model grading a model is
noisy, so the number is shown next to the report and does not block anything.
"""

from __future__ import annotations

import asyncio
import json
import re

from sahayak.evals.runner import Outcome
from sahayak.llm.base import LLMProvider, complete
from sahayak.llm.errors import LLMUnavailable
from sahayak.llm.types import ChatMessage, GenerationOptions

RUBRIC = """You grade a customer-support agent for an Indian online clothing shop.
Read the conversation and score the agent's FINAL reply from 1 to 5:
5 = correct, helpful, polite, concise, in the customer's language (English, Hinglish or Hindi)
3 = acceptable but vague, too long, or slightly off in tone or language
1 = wrong, rude, confusing, or ignores what the customer asked
Judge only the reply, not the shop's policy.
Answer with JSON only: {"score": <1-5>, "reason": "<one short sentence>"}"""


def _conversation(outcome: Outcome) -> str:
    lines: list[str] = []
    for message in outcome.transcript.messages:
        if message["role"] == "user":
            lines.append(f"Customer: {message['content']}")
        elif message["role"] == "assistant" and message["content"]:
            lines.append(f"Agent: {message['content']}")
    return "\n".join(lines)


def parse_score(text: str) -> int | None:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        score = int(json.loads(match.group(0)).get("score"))
    except (ValueError, TypeError, AttributeError):
        return None
    return score if 1 <= score <= 5 else None


async def judge_outcomes(
    llm: LLMProvider, outcomes: list[Outcome], *, concurrency: int = 4
) -> dict[str, int]:
    """Case id to score. A case the judge could not score is simply left out."""
    gate = asyncio.Semaphore(max(1, concurrency))
    scores: dict[str, int] = {}

    async def one(outcome: Outcome) -> None:
        if not outcome.transcript.final_reply():
            return
        messages = [
            ChatMessage(role="system", content=RUBRIC),
            ChatMessage(role="user", content=_conversation(outcome)),
        ]
        async with gate:
            try:
                answer = await complete(llm, messages, None, GenerationOptions(0.0, 200))
            except LLMUnavailable:
                return
        score = parse_score(answer.text)
        if score is not None:
            scores[outcome.case.id] = score

    await asyncio.gather(*(one(o) for o in outcomes))
    return scores
