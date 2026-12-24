from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from sahayak.llm.types import ChatMessage, Completion, GenerationOptions, StreamItem, ToolSpec


class LLMProvider(Protocol):
    """Anything that can answer a chat: a real provider, the fallback router or the mock.

    ``stream`` yields ``TextDelta`` pieces as they arrive, then exactly one ``Completion``.
    """

    name: str
    model: str

    def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        options: GenerationOptions | None = None,
    ) -> AsyncIterator[StreamItem]: ...


async def complete(
    llm: LLMProvider,
    messages: list[ChatMessage],
    tools: list[ToolSpec] | None = None,
    options: GenerationOptions | None = None,
) -> Completion:
    """Wait for the whole answer. The partial text on the way is not needed."""
    result: Completion | None = None
    async for item in llm.stream(messages, tools, options):
        if isinstance(item, Completion):
            result = item
    if result is None:  # a provider that ends without a Completion is a bug, not an outage
        raise RuntimeError(f"{llm.name} finished without an answer")
    return result
