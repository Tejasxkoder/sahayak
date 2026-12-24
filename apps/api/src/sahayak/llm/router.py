"""Tries the providers in order and moves on when one cannot answer.

The order is the whole policy: the first provider that works answers. A provider that fails is
skipped for a while (a cooldown) so the next request does not wait on it again:

| Failure                    | Cooldown                                   |
| -------------------------- | ------------------------------------------ |
| rate limited or out of quota | its ``Retry-After``, else the default      |
| unavailable (5xx, timeout)   | the default                                |
| bad or missing key           | ten minutes, a key does not fix itself     |
| request rejected (400)       | none, it is about this request, not the provider |

If a provider fails after it already sent some text, the next one starts the answer over and a
``StreamReset`` tells the listener to throw the partial text away.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass

from sahayak.llm.base import LLMProvider, complete
from sahayak.llm.errors import Attempt, LLMUnavailable, ProviderError
from sahayak.llm.types import (
    ChatMessage,
    Completion,
    GenerationOptions,
    ProviderStatus,
    StreamItem,
    StreamReset,
    TextDelta,
    ToolSpec,
)

log = logging.getLogger("sahayak.llm")

AUTH_COOLDOWN = 600.0
MAX_COOLDOWN = 900.0


@dataclass(frozen=True, slots=True)
class ProviderCheck:
    name: str
    model: str | None
    ok: bool
    latency_ms: int | None = None
    error: str | None = None  # a kind such as "auth", or "not_configured"
    detail: str | None = None  # what the provider said, shortened and with no key in it


class FallbackLLM:
    name = "fallback"

    def __init__(
        self,
        providers: Sequence[LLMProvider],
        *,
        cooldown_seconds: float = 60.0,
        not_configured: Sequence[str] = (),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._providers = list(providers)
        self._cooldown = cooldown_seconds
        self._not_configured = list(not_configured)
        self._clock = clock
        self._until: dict[str, float] = {}
        self._last_error: dict[str, str] = {}

    @property
    def model(self) -> str:
        return self._providers[0].model if self._providers else ""

    @property
    def provider_names(self) -> list[str]:
        return [p.name for p in self._providers]

    # ---- cooldowns --------------------------------------------------------------------------

    def _cooling_for(self, name: str) -> float:
        return max(0.0, self._until.get(name, 0.0) - self._clock())

    def _record_failure(self, error: ProviderError) -> None:
        self._last_error[error.provider] = error.kind
        if error.kind == "auth":
            seconds = AUTH_COOLDOWN
        elif error.kind == "rejected":
            return
        elif error.kind == "rate_limited" and error.retry_after:
            seconds = min(error.retry_after, MAX_COOLDOWN)
        else:
            seconds = self._cooldown
        self._until[error.provider] = self._clock() + seconds

    def _record_success(self, name: str) -> None:
        self._until.pop(name, None)
        self._last_error.pop(name, None)

    # ---- answering --------------------------------------------------------------------------

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        options: GenerationOptions | None = None,
    ) -> AsyncIterator[StreamItem]:
        if not self._providers:
            raise LLMUnavailable(
                "No AI model is set up. Add an API key (SAHAYAK_OPENROUTER_API_KEY, "
                "SAHAYAK_GROQ_API_KEY or SAHAYAK_GOOGLE_API_KEY) or set "
                "SAHAYAK_LLM_PROVIDERS=mock to try the console without a real model.",
                [Attempt(name, "not_configured") for name in self._not_configured],
                code="llm_not_configured",
            )

        attempts: list[Attempt] = []
        for provider in self._providers:
            if self._cooling_for(provider.name) > 0:
                attempts.append(Attempt(provider.name, "cooling_down"))
                continue
            sent_text = False
            try:
                async for item in provider.stream(messages, tools, options):
                    if isinstance(item, TextDelta):
                        sent_text = True
                    yield item
            except ProviderError as error:
                self._record_failure(error)
                attempts.append(Attempt(provider.name, error.kind))
                log.warning(
                    "llm provider failed",
                    extra={
                        "provider": provider.name,
                        "kind": error.kind,
                        "status": error.status,
                        "detail": error.message,
                    },
                )
                if sent_text:
                    yield StreamReset(provider.name)
                continue
            self._record_success(provider.name)
            return

        raise LLMUnavailable(
            "The AI model could not answer right now. Please try again in a minute.", attempts
        )

    async def complete(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        options: GenerationOptions | None = None,
    ) -> Completion:
        return await complete(self, messages, tools, options)

    # ---- diagnosing -------------------------------------------------------------------------

    def status(self) -> list[ProviderStatus]:
        ready = [
            ProviderStatus(
                name=p.name,
                model=p.model,
                state="cooling_down" if self._cooling_for(p.name) > 0 else "ready",
                cooling_seconds=round(self._cooling_for(p.name)),
                last_error=self._last_error.get(p.name),
            )
            for p in self._providers
        ]
        missing = [
            ProviderStatus(name=name, model=None, state="not_configured")
            for name in self._not_configured
        ]
        return ready + missing

    async def check(self) -> list[ProviderCheck]:
        """Ask every provider, one by one, a question with a one-word answer.

        Cooldowns are ignored, and a success clears one, so this is also how to find out whether
        a fixed key works. A failure here does not start a cooldown.
        """
        probe = [ChatMessage(role="user", content="Reply with the single word OK.")]
        options = GenerationOptions(temperature=0.0, max_tokens=16)
        results: list[ProviderCheck] = []
        for provider in self._providers:
            started = time.monotonic()
            try:
                answer = await complete(provider, probe, None, options)
            except ProviderError as error:
                self._last_error[provider.name] = error.kind
                results.append(
                    ProviderCheck(
                        provider.name, provider.model, False, error=error.kind, detail=error.message
                    )
                )
            else:
                self._record_success(provider.name)
                results.append(
                    ProviderCheck(
                        provider.name,
                        answer.model or provider.model,
                        True,
                        latency_ms=round((time.monotonic() - started) * 1000),
                    )
                )
        results += [
            ProviderCheck(name, None, False, error="not_configured", detail="no API key set")
            for name in self._not_configured
        ]
        return results
