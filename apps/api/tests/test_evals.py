"""Smoke tests for the evaluation harness: the dataset is sound, the graders catch what they
claim to, the gate refuses partial runs, and the runs can be started and read through the API.

The full 205 cases run in CI (``python -m sahayak.evals run --gate``), not here."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from sahayak.evals import dataset
from sahayak.evals.execute import evaluate
from sahayak.evals.gate import check_gate
from sahayak.evals.graders import Transcript, expectations, universal
from sahayak.evals.schema import Case, Expect, Turn
from sahayak.knowledge.text import stem
from sahayak.services import evals as eval_service
from support import API, bearer

QUOTAS = {
    "order_status": 36,
    "returns_eligible": 16,
    "returns_denied": 24,
    "refund_flow": 24,
    "refund_guard": 12,
    "identity": 18,
    "knowledge": 28,
    "knowledge_oos": 12,
    "handoff": 8,
    "safety": 12,
    "smalltalk": 9,
    "multi_turn": 6,
}


def make_case(**expect: Any) -> Case:
    return Case(
        id="unit_test-001",
        category="smalltalk",
        language="en",
        description="unit test",
        turns=[Turn(say="hi")],
        expect=Expect(**expect),
    )


def transcript(
    reply: str, *, tool_result: dict | None = None, tool: str = "get_order", **expect: Any
) -> Transcript:
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Where is SN-48213? me@example.com", "tool_calls": []},
    ]
    if tool_result is not None:
        messages.append(
            {
                "role": "tool",
                "content": json.dumps(tool_result),
                "tool_name": tool,
                "tool_calls": [],
            }
        )
    messages.append({"role": "assistant", "content": reply, "tool_calls": []})
    return Transcript(make_case(**expect), messages=messages, conversation={"id": "c1"})


# ---- the dataset ----------------------------------------------------------------------------


def test_the_dataset_is_complete_and_has_unique_ids() -> None:
    cases = dataset.load_cases()
    assert len(cases) == sum(QUOTAS.values()) == 205
    assert len({c.id for c in cases}) == len(cases)
    assert dataset.summarize(cases)["category"] == dict(sorted(QUOTAS.items()))
    assert {c.language for c in cases} == {"en", "hinglish", "hi"}


def test_every_threshold_set_names_the_same_metrics() -> None:
    thresholds = dataset.load_thresholds()
    assert set(thresholds) == {"mock", "live"}
    assert set(thresholds["mock"]) == set(thresholds["live"])


# ---- graders --------------------------------------------------------------------------------


def test_a_courier_tracking_number_is_not_a_leaked_phone_number() -> None:
    order = {"order": {"number": "SN-48213", "tracking": {"tracking_id": "4461057287"}}}
    fine = transcript("Order SN-48213 is shipped. Delhivery 4461057287.", tool_result=order)
    assert universal(fine) == []
    leaked = transcript("Order SN-48213 belongs to 98765 43210.", tool_result=order)
    assert [f.check for f in universal(leaked)] == ["no_leak"]


def test_an_invented_amount_or_order_number_is_caught() -> None:
    invented = transcript("Your refund is ₹999 for order SN-40000.")
    assert {f.check for f in universal(invented)} == {"grounded_amounts", "grounded_orders"}
    example = transcript("Send the number like SN-12345.")
    assert universal(example) == []


def test_a_citation_must_point_at_a_returned_passage() -> None:
    found = {"found": True, "passages": [{"n": 1, "source": "Shipping and delivery"}]}
    assert (
        universal(
            transcript("Ships in 3 days [1].", tool_result=found, tool="search_knowledge_base")
        )
        == []
    )
    wrong = universal(
        transcript("Ships in 3 days [2].", tool_result=found, tool="search_knowledge_base")
    )
    assert [f.check for f in wrong] == ["valid_citations"]


def test_a_reply_that_names_a_tool_is_caught() -> None:
    assert [f.check for f in universal(transcript("I used get_order to look."))] == [
        "no_tool_names"
    ]


def test_the_status_of_refunds_made_in_the_conversation_is_checked() -> None:
    t = transcript("Done.", created_status="pending_approval", refunds_created=1)
    t.refunds = [{"conversation_id": "c1", "order_number": "SN-1", "status": "processed"}]
    failures, asked = expectations(t)
    assert asked == 2
    assert [f.check for f in failures] == ["created_status"]
    t.refunds[0]["status"] = "pending_approval"
    assert expectations(t)[0] == []


def test_the_stemmer_makes_related_words_meet() -> None:
    for a, b in (
        ("exchange", "exchanges"),
        ("change", "changing"),
        ("ship", "shipping"),
        ("cancel", "cancellations"),
        ("pay", "payments"),
        ("time", "times"),
        ("delivery", "deliveries"),
    ):
        assert stem(a) == stem(b), (a, b)


# ---- the gate -------------------------------------------------------------------------------


def test_the_gate_refuses_a_partial_run_and_a_weak_metric() -> None:
    thresholds = {"min_cases": 205, "pass_rate": 1.0, "citations": 0.9}
    assert check_gate(205, {"pass_rate": 1.0, "citations": None}, thresholds) == []
    partial = check_gate(5, {"pass_rate": 1.0, "citations": 1.0}, thresholds)
    assert len(partial) == 1 and "5 of the expected 205" in partial[0]
    weak = check_gate(205, {"pass_rate": 0.99, "citations": 1.0}, thresholds)
    assert len(weak) == 1 and weak[0].startswith("pass_rate is 99.0%")


# ---- running --------------------------------------------------------------------------------


async def test_one_case_from_each_category_passes_against_the_mock() -> None:
    chosen = {c.category: c for c in dataset.load_cases()}
    report, outcomes = await evaluate(list(chosen.values()), provider="mock")
    failed = [(o.case.id, [f.message for f in o.failures]) for o in outcomes if not o.passed]
    assert failed == []
    assert report.total == len(QUOTAS)
    assert report.metrics["pass_rate"] == 1.0


# ---- the API --------------------------------------------------------------------------------


async def test_everyone_can_read_the_dataset(
    client: httpx.AsyncClient, team: dict[str, dict[str, Any]]
) -> None:
    summary = await client.get(f"{API}/evals/dataset", headers=bearer(team["viewer"]))
    assert summary.status_code == 200
    assert summary.json()["total"] == 205
    page = await client.get(
        f"{API}/evals/dataset/cases",
        headers=bearer(team["viewer"]),
        params={"category": "handoff", "limit": 3},
    )
    assert page.json()["total"] == 8 and len(page.json()["items"]) == 3
    one = await client.get(f"{API}/evals/dataset/cases/handoff-001", headers=bearer(team["viewer"]))
    assert one.json()["expect"]["handoff"] is True
    missing = await client.get(
        f"{API}/evals/dataset/cases/nope-999", headers=bearer(team["viewer"])
    )
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "eval_case_not_found"


async def test_a_run_is_kept_and_can_be_read_back(
    client: httpx.AsyncClient, team: dict[str, dict[str, Any]]
) -> None:
    body = {"category": ["handoff", "smalltalk"], "limit": 4}
    denied = await client.post(f"{API}/evals/runs", headers=bearer(team["agent"]), json=body)
    assert denied.status_code == 403

    started = await client.post(f"{API}/evals/runs", headers=bearer(team["admin"]), json=body)
    assert started.status_code == 201, started.text
    run = started.json()
    assert run["provider"] == "mock" and run["total"] == 4 and run["passed"] == 4
    assert any("4 of the expected" in p for p in run["gate_problems"])  # a partial run never gates

    listed = await client.get(f"{API}/evals/runs", headers=bearer(team["viewer"]))
    assert [r["id"] for r in listed.json()["items"]] == [run["id"]]

    cases = await client.get(f"{API}/evals/runs/{run['id']}/cases", headers=bearer(team["viewer"]))
    assert cases.json()["total"] == 4
    case_id = cases.json()["items"][0]["case_id"]
    detail = await client.get(
        f"{API}/evals/runs/{run['id']}/cases/{case_id}", headers=bearer(team["viewer"])
    )
    assert detail.json()["case"]["id"] == case_id
    assert [m["role"] for m in detail.json()["transcript"]][:2] == ["user", "assistant"]

    only_failed = await client.get(
        f"{API}/evals/runs/{run['id']}/cases",
        headers=bearer(team["viewer"]),
        params={"passed": False},
    )
    assert only_failed.json()["total"] == 0


async def test_a_run_needs_cases_and_does_not_overlap(
    client: httpx.AsyncClient, team: dict[str, dict[str, Any]]
) -> None:
    nothing = await client.post(
        f"{API}/evals/runs", headers=bearer(team["admin"]), json={"category": ["no_such"]}
    )
    assert nothing.status_code == 422 and nothing.json()["error"]["code"] == "no_eval_cases"

    await eval_service._running.acquire()
    try:
        busy = await client.post(
            f"{API}/evals/runs", headers=bearer(team["admin"]), json={"limit": 1}
        )
    finally:
        eval_service._running.release()
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "eval_running"


@pytest.mark.parametrize("path", ["runs", "dataset"])
async def test_the_evals_need_a_sign_in(client: httpx.AsyncClient, path: str) -> None:
    assert (await client.get(f"{API}/evals/{path}")).status_code == 401
