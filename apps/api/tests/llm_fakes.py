"""Stand-ins for AI providers, shared by the tests that must control exactly what happens."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from sahayak.llm import (
    ChatMessage,
    Completion,
    GenerationOptions,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)


@dataclass
class Scripted:
    """Plays back one outcome per call: text to say, a finished Completion (such as a tool call)
    or an error to raise, with optional text sent first."""

    name: str
    plan: list[object] = field(default_factory=list)
    model: str = "scripted-1"
    calls: int = 0

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        options: GenerationOptions | None = None,
    ) -> AsyncIterator[TextDelta | Completion]:
        step = self.plan[min(self.calls, len(self.plan) - 1)]
        self.calls += 1
        if isinstance(step, tuple):  # (text sent first, then the error)
            text, error = step
            if text:
                yield TextDelta(text)
            raise error
        if isinstance(step, Exception):
            raise step
        if isinstance(step, Completion):  # a finished answer, such as tool_call_step()
            yield step
            return
        assert isinstance(step, str)
        yield TextDelta(step)
        yield Completion(step, (), Usage(1, 1), self.name, self.model)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def err(provider: str, kind: str, **kw: float) -> ProviderError:
    return ProviderError(provider, kind, "nope", **kw)  # type: ignore[arg-type]


def tool_call_step(name: str, **arguments: object) -> Completion:
    """A scripted step in which the model asks for a tool instead of answering."""
    call = ToolCall(id="call_scripted", name=name, arguments=dict(arguments))
    return Completion("", (call,), Usage(1, 1), "scripted", "scripted-1", "tool_calls")


# ---- the wire format of an OpenAI-style streamed answer ----


def sse(*chunks: dict[str, Any] | str) -> httpx.Response:
    lines = [c if isinstance(c, str) else f"data: {json.dumps(c)}" for c in chunks]
    body = "\n\n".join(lines) + "\n\ndata: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def delta(**fields: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": fields, "finish_reason": None}]}


def finish(reason: str = "stop", **extra: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}], **extra}
