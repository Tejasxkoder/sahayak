"""Slows down guessing passwords.

Failed sign-ins are counted three ways, so that neither a patient attacker nor an angry one gets
far: per email and address together (the normal case, a person who forgot), per address (one
machine trying many accounts) and per email (many machines trying one account). Only the
first one locks out the person at their own address, so an attacker cannot lock the real owner
out of their account from somewhere else, short of the much higher per-email limit.

The count is of the email that was typed, whether or not an account has it, so a lockout says
nothing about which emails are registered.
"""

from __future__ import annotations

from sahayak.core.config import Settings
from sahayak.core.errors import TooManyRequests
from sahayak.core.ratelimit import RateLimiter


class LoginGuard:
    def __init__(self, limiter: RateLimiter, settings: Settings) -> None:
        self._limiter = limiter
        self._window = settings.login_lockout_seconds
        n = settings.login_max_failures
        self._limits = (("pair", n), ("address", n * 4), ("email", n * 10))

    def _keys(self, email: str, address: str) -> list[tuple[str, int]]:
        email = email.strip().lower()
        names = {"pair": f"{email}|{address}", "address": address, "email": email}
        return [(f"login:{kind}:{names[kind]}", limit) for kind, limit in self._limits]

    def check(self, email: str, address: str) -> None:
        """Raise 429 while any of the three counts is at its limit."""
        for key, limit in self._keys(email, address):
            decision = self._limiter.check(key, limit=limit, window=self._window)
            if not decision.allowed:
                raise TooManyRequests(
                    "Too many failed sign-in attempts. "
                    f"Try again in {max(1, decision.retry_after // 60)} minutes.",
                    retry_after=decision.retry_after,
                    code="login_locked",
                )

    def failed(self, email: str, address: str) -> None:
        for key, limit in self._keys(email, address):
            self._limiter.hit(key, limit=limit, window=self._window)

    def succeeded(self, email: str, address: str) -> None:
        self._limiter.reset(self._keys(email, address)[0][0])
