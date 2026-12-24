"""Limits on how often one caller may do something.

A sliding window kept in memory: each key remembers when its last hits happened, and a new hit
is allowed while fewer than ``limit`` of them fall inside the window. That is enough for one
server process. Redis would let several share the counts, and is deliberately not added yet.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from starlette.requests import HTTPConnection

from sahayak.core.config import Settings
from sahayak.core.errors import TooManyRequests

MAX_KEYS = 50_000  # a flood of distinct callers must not be able to grow memory without limit


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    retry_after: int = 0  # seconds until one more hit would be allowed
    remaining: int = 0


class RateLimiter:
    def __init__(
        self, *, enabled: bool = True, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._enabled = enabled
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._until: dict[str, float] = {}  # when every hit of a key has aged out
        self._calls = 0

    def _window(self, key: str, window: float, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - window:
            hits.popleft()
        return hits

    def _decide(self, hits: deque[float], limit: int, window: float, now: float) -> Decision:
        if len(hits) < limit:
            return Decision(True, remaining=limit - len(hits))
        return Decision(False, retry_after=max(1, math.ceil(hits[-limit] + window - now)))

    def check(self, key: str, *, limit: int, window: float) -> Decision:
        """Would one more hit be allowed? Records nothing."""
        if not self._enabled:
            return Decision(True, remaining=limit)
        return self._decide(self._window(key, window, self._clock()), limit, window, self._clock())

    def hit(self, key: str, *, limit: int, window: float) -> Decision:
        """Count one hit, unless the limit is already reached. Returns what happened."""
        if not self._enabled:
            return Decision(True, remaining=limit)
        now = self._clock()
        hits = self._window(key, window, now)
        decision = self._decide(hits, limit, window, now)
        if decision.allowed:
            hits.append(now)
            self._until[key] = max(self._until.get(key, 0.0), now + window)
            decision = Decision(True, remaining=limit - len(hits))
        self._sweep(now)
        return decision

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)
        self._until.pop(key, None)

    def enforce(self, key: str, *, limit: int, window: float, what: str) -> None:
        """Count a hit and raise 429 when the allowance is used up."""
        decision = self.hit(key, limit=limit, window=window)
        if not decision.allowed:
            raise TooManyRequests(
                f"Too many {what}. Try again in {decision.retry_after} seconds.",
                retry_after=decision.retry_after,
            )

    def _sweep(self, now: float) -> None:
        self._calls += 1
        if self._calls % 500 and len(self._hits) < MAX_KEYS:
            return
        for key in [k for k, until in self._until.items() if until <= now]:
            self.reset(key)
        if len(self._hits) >= MAX_KEYS:  # still too many live keys: drop the oldest ones
            for key in sorted(self._until, key=self._until.__getitem__)[: MAX_KEYS // 10]:
                self.reset(key)


def client_address(connection: HTTPConnection, settings: Settings) -> str:
    """Who is calling, as far as this server can tell.

    Behind a proxy the address of the connection is the proxy's, and the caller's is the last
    entry of X-Forwarded-For, the one the proxy itself added. Earlier entries are whatever the
    caller wrote, so they are never trusted.
    """
    if settings.trust_proxy:
        forwarded = connection.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[-1].strip()[:64] or "unknown"
    return connection.client.host if connection.client else "unknown"
