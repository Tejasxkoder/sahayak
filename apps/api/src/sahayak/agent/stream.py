"""Runs one agent turn and hands its live events out as server-sent events.

Shared by the console and the public API. They differ in what they let through: the console sees
the tool calls, the customer must not.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from sahayak.agent.runtime import TurnResult, run_turn
from sahayak.core.errors import AppError
from sahayak.knowledge import Embedder
from sahayak.llm import FallbackLLM
from sahayak.models import Conversation
from sahayak.services import conversations as conversation_service
from sahayak.services import workspace as workspace_service

log = logging.getLogger("sahayak.agent")

CONSOLE_EVENTS = frozenset({"user_message", "token", "reset", "tool_call", "tool_result"})
PUBLIC_EVENTS = frozenset({"token", "reset"})

# Builds the final "done" event from the finished turn.
Finish = Callable[[Conversation, TurnResult], dict[str, Any]]


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def turn_events(
    *,
    sessionmaker: async_sessionmaker,  # type: ignore[type-arg]
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    text: str,
    llm: FallbackLLM,
    max_steps: int,
    embedder: Embedder | None = None,
    now: datetime,
    forward: frozenset[str],
    finish: Finish,
) -> AsyncIterator[str]:
    """Runs the turn in a task and relays its live events. If the reader goes away, the turn is
    cancelled and, as it never reached its commit, leaves nothing behind.

    Only the events named in ``forward`` are relayed, then ``done`` (shaped by ``finish``) or
    ``error``."""
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def emit(event: str, data: dict[str, Any]) -> None:
        if event in forward:
            await queue.put((event, data))

    async def work() -> None:
        try:
            # The request's own session is closed by the time a stream is read, so the turn
            # opens its own.
            async with sessionmaker() as session:
                conversation = await conversation_service.get_conversation(
                    session, workspace_id, conversation_id, for_update=True
                )
                workspace = await workspace_service.get_workspace(session, workspace_id)
                result = await run_turn(
                    session=session,
                    llm=llm,
                    embedder=embedder,
                    workspace=workspace,
                    conversation=conversation,
                    text=text,
                    now=now,
                    max_steps=max_steps,
                    emit=emit,
                )
                await queue.put(("done", finish(conversation, result)))
        except AppError as error:
            await queue.put(("error", {"code": error.code, "message": error.message}))
        except Exception:
            log.exception("streamed turn failed")
            await queue.put(
                ("error", {"code": "internal_error", "message": "Something went wrong."})
            )
        finally:
            await queue.put(None)

    task = asyncio.create_task(work())
    try:
        while (item := await queue.get()) is not None:
            yield sse(*item)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
