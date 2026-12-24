from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sahayak.core.errors import AppError

ErrorKind = Literal["rate_limited", "unavailable", "auth", "rejected"]


class ProviderError(Exception):
    """One provider could not answer. The router decides whether another one should."""

    def __init__(
        self,
        provider: str,
        kind: ErrorKind,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(f"{provider}: {kind}: {message}")
        self.provider = provider
        self.kind: ErrorKind = kind
        self.message = message
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Attempt:
    provider: str
    outcome: str  # an error kind, "cooling_down" or "ok"


class LLMUnavailable(AppError):
    """No provider could answer. Shown to the caller as 503 with what was tried, no secrets."""

    status_code = 503

    def __init__(self, message: str, attempts: list[Attempt], *, code: str = "llm_unavailable"):
        super().__init__(
            message,
            code=code,
            details=[{"provider": a.provider, "outcome": a.outcome} for a in attempts],
        )
        self.attempts = attempts
