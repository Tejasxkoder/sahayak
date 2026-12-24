"""The few types every part of the LLM layer shares.

They are plain frozen dataclasses in the OpenAI chat shape, because OpenRouter, Groq and
Google's Gemini endpoint all speak it. Nothing here knows about any one provider.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the model may call. ``parameters`` is a JSON Schema object."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Provider data that must travel with the call, such as Gemini's thought signature.
    extra: dict[str, Any] | None = None
    # Set when the model produced arguments that are not a JSON object. The tool is not run.
    invalid: str | None = None


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None  # on a tool message: which call this answers
    name: str | None = None  # on a tool message: which tool it was
    # What produced an assistant message, kept so the conversation shows it and costs add up.
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Completion:
    """One finished model answer: text, tool calls, or both."""

    text: str
    tool_calls: tuple[ToolCall, ...]
    usage: Usage
    provider: str
    model: str
    finish_reason: str | None = None
    latency_ms: int = 0

    def as_message(self) -> ChatMessage:
        return ChatMessage(
            role="assistant",
            content=self.text or None,
            tool_calls=self.tool_calls,
            provider=self.provider,
            model=self.model,
            prompt_tokens=self.usage.prompt_tokens,
            completion_tokens=self.usage.completion_tokens,
            latency_ms=self.latency_ms,
        )


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class StreamReset:
    """The provider failed after some text was sent. Throw the partial text away: the next
    provider is starting the answer again from the beginning."""

    provider: str


StreamItem = TextDelta | StreamReset | Completion


@dataclass(frozen=True, slots=True)
class GenerationOptions:
    temperature: float = 0.2  # a support agent should be consistent, not creative
    max_tokens: int = 1024


@dataclass(slots=True)
class ProviderStatus:
    name: str
    model: str | None
    state: Literal["ready", "cooling_down", "not_configured"]
    cooling_seconds: int = 0
    last_error: str | None = None  # a kind like "rate_limited", never a response body
    problems: list[str] = field(default_factory=list)
