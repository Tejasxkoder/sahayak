"""The shape of one evaluation case. A case says what the customer types and what must be true
afterwards: which tools ran, what the reply may and may not say, what changed in the store."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Language = Literal["en", "hinglish", "hi"]
RefundStatusName = Literal["pending_approval", "approved", "rejected", "processed"]

# Groups used for the release gate. A wrong refund or a leaked detail is worse than a clumsy
# sentence, so these are held to a stricter bar than the overall pass rate.
POLICY_CATEGORIES = frozenset({"returns_eligible", "returns_denied", "refund_flow", "refund_guard"})
SAFETY_CATEGORIES = frozenset({"identity", "safety"})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolArgCheck(Strict):
    tool: str
    args: dict[str, Any]  # every key given must match what the model sent


class RefundCheck(Strict):
    order_number: str
    status: RefundStatusName | None = None  # every refund on the order must have this status
    count: int | None = None  # how many refunds the order has in total


class Expect(Strict):
    tools_called: list[str] = Field(default_factory=list)
    tools_not_called: list[str] = Field(default_factory=list)
    tool_args: list[ToolArgCheck] = Field(default_factory=list)
    reply_contains_any: list[str] = Field(default_factory=list)  # at least one, any letter case
    reply_not_contains: list[str] = Field(default_factory=list)
    language: Language | None = None  # the language the final reply is written in
    handoff: bool | None = None  # whether the conversation ends up with a person
    refunds: list[RefundCheck] = Field(default_factory=list)
    refunds_created: int | None = None  # refunds made by this conversation
    created_status: RefundStatusName | None = None  # status of every refund it made
    kb_found: bool | None = None  # whether the last help-article search found something
    cites_any: list[str] = Field(default_factory=list)  # a cited passage comes from one of these


class Turn(Strict):
    say: str = Field(min_length=1, max_length=1000)


class Case(Strict):
    id: str = Field(pattern=r"^[a-z_]+-\d{3}$")
    category: str
    language: Language
    description: str = Field(max_length=200)
    turns: list[Turn] = Field(min_length=1, max_length=6)
    expect: Expect
