from __future__ import annotations

import enum


class ActorType(enum.StrEnum):
    """Who did something. Refunds and the audit log both record it."""

    user = "user"  # a person signed in to the console
    agent = "agent"  # the AI support agent
    system = "system"  # a scheduled job or a migration
