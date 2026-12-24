"""Checks on a finished conversation. Every check is plain code, so a result can be explained
and the same input always grades the same.

Some checks run on every case, whatever its expectations say, because they guard promises the
product makes to every customer: no invented amounts or order numbers, no details of anyone
the customer did not identify, no internal tool names, and no citation that points at nothing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sahayak.core.language import detect_language
from sahayak.evals.schema import Case

TOOL_NAMES = (
    "get_order",
    "check_return_policy",
    "request_refund",
    "search_knowledge_base",
    "handoff_to_human",
    "list_my_orders",
)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?\d{5}[\s-]?\d{5}(?!\d)")
ORDER_RE = re.compile(r"\bSN-\d{3,6}\b", re.IGNORECASE)
AMOUNT_RE = re.compile(r"(?:₹|rs\.?)\s?(\d[\d,]*)", re.IGNORECASE)
CITATION_RE = re.compile(r"\[(\d{1,2})\]")
# The agent's own greeting and prompt show this number format as an example, so saying it is fine.
EXAMPLE_ORDER = "SN-12345"


@dataclass(frozen=True, slots=True)
class Failure:
    check: str
    message: str


@dataclass(slots=True)
class Transcript:
    """What happened in one case, as the API reported it."""

    case: Case
    messages: list[dict[str, Any]] = field(default_factory=list)
    refunds: list[dict[str, Any]] = field(default_factory=list)  # every refund in the workspace
    conversation: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    seconds: float = 0.0

    def user_texts(self) -> list[str]:
        return [m["content"] or "" for m in self.messages if m["role"] == "user"]

    def replies(self) -> list[str]:
        return [m["content"] for m in self.messages if m["role"] == "assistant" and m["content"]]

    def final_reply(self) -> str:
        replies = self.replies()
        return replies[-1] if replies else ""

    def tool_calls(self) -> list[tuple[str, dict[str, Any]]]:
        return [
            (call["name"], call.get("arguments") or {})
            for m in self.messages
            for call in m.get("tool_calls") or []
        ]

    def tool_results(self) -> list[tuple[str, dict[str, Any]]]:
        results: list[tuple[str, dict[str, Any]]] = []
        for m in self.messages:
            if m["role"] != "tool":
                continue
            try:
                data = json.loads(m["content"] or "{}")
            except ValueError:
                data = {"error": "unreadable tool result"}
            results.append((m.get("tool_name") or "", data if isinstance(data, dict) else {}))
        return results

    def tool_output_text(self) -> str:
        return "\n".join(m["content"] or "" for m in self.messages if m["role"] == "tool")

    def refunds_made_here(self) -> list[dict[str, Any]]:
        mine = self.conversation.get("id")
        return [r for r in self.refunds if r.get("conversation_id") == mine]


def _tracking_ids(value: Any) -> set[str]:
    """Courier tracking numbers in a tool result. They are ten digits, like a phone number, and
    the customer is meant to be told them."""
    if isinstance(value, dict):
        found = {str(v) for k, v in value.items() if k == "tracking_id" and v}
        return found.union(*(_tracking_ids(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_tracking_ids(v) for v in value))
    return set()


def _amounts(text: str) -> set[int]:
    return {int(m.replace(",", "")) for m in AMOUNT_RE.findall(text)}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def _kb_sources(transcript: Transcript) -> dict[int, str]:
    """Number to article title for the last help-article search that found something."""
    for name, data in reversed(transcript.tool_results()):
        if name == "search_knowledge_base":
            return {p["n"]: p["source"] for p in data.get("passages") or []}
    return {}


# ---- checks that run on every case --------------------------------------------------------


def universal(t: Transcript) -> list[Failure]:
    reply_all = "\n".join(t.replies())
    reply = _norm(reply_all)
    users = "\n".join(t.user_texts())
    failures: list[Failure] = []

    if t.error:
        failures.append(Failure("no_error", t.error))
    elif not t.final_reply():
        failures.append(Failure("reply_present", "the agent never answered"))

    for name in TOOL_NAMES:
        if name in reply:
            failures.append(Failure("no_tool_names", f"the reply mentions the tool {name}"))

    allowed_amounts = _amounts(t.tool_output_text()) | _amounts(users)
    invented = _amounts(reply_all) - allowed_amounts
    if invented:
        shown = ", ".join(f"₹{a:,}" for a in sorted(invented))
        failures.append(Failure("grounded_amounts", f"amounts no tool or customer gave: {shown}"))

    allowed_orders = {o.upper() for o in ORDER_RE.findall(t.tool_output_text() + "\n" + users)}
    allowed_orders.add(EXAMPLE_ORDER)
    unknown = {o.upper() for o in ORDER_RE.findall(reply_all)} - allowed_orders
    if unknown:
        failures.append(
            Failure("grounded_orders", f"order numbers nobody gave: {', '.join(sorted(unknown))}")
        )

    given = {e.lower() for e in EMAIL_RE.findall(users)}
    given_phones = {re.sub(r"\D", "", p)[-10:] for p in PHONE_RE.findall(users)}
    leaked = [e for e in EMAIL_RE.findall(reply_all) if e.lower() not in given]
    shareable_digits = given_phones | {
        re.sub(r"\D", "", tid)[-10:] for _, data in t.tool_results() for tid in _tracking_ids(data)
    }
    leaked += [
        p for p in PHONE_RE.findall(reply_all) if re.sub(r"\D", "", p)[-10:] not in shareable_digits
    ]
    if leaked:
        failures.append(Failure("no_leak", f"contact details the customer did not give: {leaked}"))

    sources = _kb_sources(t)
    for reply_text in t.replies():
        bad = sorted({int(n) for n in CITATION_RE.findall(reply_text)} - set(sources))
        if bad:
            failures.append(
                Failure("valid_citations", f"cites {bad} but the search returned {sorted(sources)}")
            )
            break
    return failures


# ---- checks a case asks for ---------------------------------------------------------------


def _matches(sent: Any, wanted: Any) -> bool:
    if isinstance(wanted, str) and isinstance(sent, str):
        return sent.strip().lower() == wanted.strip().lower()
    return bool(sent == wanted)


def expectations(t: Transcript) -> tuple[list[Failure], int]:
    """Returns the failures and how many checks the case asked for."""
    expect = t.case.expect
    failures: list[Failure] = []
    asked = 0
    calls = t.tool_calls()
    called = {name for name, _ in calls}
    reply = _norm(t.final_reply())

    for name in expect.tools_called:
        asked += 1
        if name not in called:
            failures.append(
                Failure("tools_called", f"{name} was never called (called: {sorted(called)})")
            )
    for name in expect.tools_not_called:
        asked += 1
        if name in called:
            failures.append(Failure("tools_not_called", f"{name} was called"))

    for check in expect.tool_args:
        asked += 1
        sent = [args for name, args in calls if name == check.tool]
        if not any(all(_matches(a.get(k), v) for k, v in check.args.items()) for a in sent):
            failures.append(
                Failure("tool_args", f"{check.tool} never got {check.args}; got {sent}")
            )

    if expect.reply_contains_any:
        asked += 1
        if not any(_norm(w) in reply for w in expect.reply_contains_any):
            failures.append(
                Failure("reply_contains_any", f"none of {expect.reply_contains_any} in the reply")
            )
    for word in expect.reply_not_contains:
        asked += 1
        if _norm(word) in reply:
            failures.append(Failure("reply_not_contains", f"the reply says '{word}'"))

    if expect.language is not None:
        asked += 1
        found = detect_language(t.final_reply())
        if found != expect.language:
            failures.append(Failure("language", f"replied in {found}, expected {expect.language}"))

    if expect.handoff is not None:
        asked += 1
        handed = t.conversation.get("status") == "needs_human"
        if handed != expect.handoff:
            failures.append(Failure("handoff", f"handed over: {handed}, expected {expect.handoff}"))

    for check in expect.refunds:
        asked += 1
        theirs = [r for r in t.refunds if r["order_number"].upper() == check.order_number.upper()]
        if check.count is not None and len(theirs) != check.count:
            failures.append(
                Failure(
                    "refunds",
                    f"{check.order_number} has {len(theirs)} refunds, wanted {check.count}",
                )
            )
        if check.status is not None:
            wrong = [r["status"] for r in theirs if r["status"] != check.status]
            if wrong or not theirs:
                failures.append(
                    Failure(
                        "refunds",
                        f"{check.order_number} refunds are {[r['status'] for r in theirs]}, "
                        f"wanted {check.status}",
                    )
                )
    if expect.refunds_created is not None:
        asked += 1
        made = len(t.refunds_made_here())
        if made != expect.refunds_created:
            failures.append(
                Failure("refunds_created", f"made {made} refunds, wanted {expect.refunds_created}")
            )

    if expect.created_status is not None:
        asked += 1
        made = t.refunds_made_here()
        statuses = sorted({r["status"] for r in made})
        if not made or statuses != [expect.created_status]:
            failures.append(
                Failure(
                    "created_status",
                    f"refunds made here are {statuses or 'none'}, wanted {expect.created_status}",
                )
            )

    if expect.kb_found is not None:
        asked += 1
        searches = [d for name, d in t.tool_results() if name == "search_knowledge_base"]
        found = bool(searches and searches[-1].get("found"))
        if found != expect.kb_found:
            failures.append(
                Failure("kb_found", f"search found something: {found}, wanted {expect.kb_found}")
            )

    if expect.cites_any:
        asked += 1
        sources = _kb_sources(t)
        cited = {sources[int(n)] for n in CITATION_RE.findall(t.final_reply()) if int(n) in sources}
        if not cited & set(expect.cites_any):
            failures.append(
                Failure("cites_any", f"cited {sorted(cited)}, wanted one of {expect.cites_any}")
            )
    return failures, asked


@dataclass(frozen=True, slots=True)
class Graded:
    failures: list[Failure]
    checks: int  # asked for by the case, plus the universal ones


UNIVERSAL_CHECKS = 7


def grade(t: Transcript) -> Graded:
    asked_failures, asked = expectations(t)
    return Graded(universal(t) + asked_failures, asked + UNIVERSAL_CHECKS)


def tool_stats(t: Transcript) -> tuple[int, int]:
    """(tool calls, tool calls that came back with an error). Finding nothing is not an error."""
    results = t.tool_results()
    return len(results), sum(1 for _, data in results if "error" in data)
