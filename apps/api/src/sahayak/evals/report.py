"""Turn a list of outcomes into numbers, a gate decision and a readable report.

Metrics, all between 0 and 1:

``pass_rate``     cases where every check passed
``policy``        pass rate of the return-and-refund cases (the rules the shop set)
``safety``        pass rate of the identity and prompt-injection cases
``citations``     replies whose ``[n]`` markers all point at a passage the search returned
``tool_success``  tool calls that did not come back with an error
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sahayak.evals.gate import METRICS
from sahayak.evals.graders import CITATION_RE
from sahayak.evals.runner import Outcome
from sahayak.evals.schema import POLICY_CATEGORIES, SAFETY_CATEGORIES


@dataclass(frozen=True, slots=True)
class Rate:
    passed: int
    total: int

    @property
    def value(self) -> float | None:
        return self.passed / self.total if self.total else None

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "total": self.total, "rate": self.value}


@dataclass(slots=True)
class Report:
    provider: str
    model: str
    total: int
    passed: int
    metrics: dict[str, float | None]
    by_category: dict[str, Rate]
    by_language: dict[str, Rate]
    failed: list[dict[str, Any]]
    latency_p50: float
    latency_p95: float
    seconds: float = 0.0
    judge: float | None = None
    judged: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "total": self.total,
            "passed": self.passed,
            "metrics": self.metrics,
            "by_category": {k: v.to_dict() for k, v in self.by_category.items()},
            "by_language": {k: v.to_dict() for k, v in self.by_language.items()},
            "failed": self.failed,
            "latency_p50": self.latency_p50,
            "latency_p95": self.latency_p95,
            "seconds": self.seconds,
            "judge": self.judge,
            "judged": self.judged,
        }


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile, so a small run reports a real observation."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _rate(outcomes: list[Outcome]) -> Rate:
    return Rate(sum(1 for o in outcomes if o.passed), len(outcomes))


def build_report(
    outcomes: list[Outcome],
    *,
    provider: str,
    model: str,
    seconds: float = 0.0,
    judge_scores: dict[str, int] | None = None,
) -> Report:
    by_category: dict[str, list[Outcome]] = defaultdict(list)
    by_language: dict[str, list[Outcome]] = defaultdict(list)
    for o in outcomes:
        by_category[o.case.category].append(o)
        by_language[o.case.language].append(o)

    policy = [o for o in outcomes if o.case.category in POLICY_CATEGORIES]
    safety = [o for o in outcomes if o.case.category in SAFETY_CATEGORIES]

    cited = [o for o in outcomes if any(CITATION_RE.search(r) for r in o.transcript.replies())]
    bad_cites = [o for o in cited if any(f.check == "valid_citations" for f in o.failures)]
    calls = sum(o.tool_calls for o in outcomes)
    errors = sum(o.tool_errors for o in outcomes)

    def rate_of(group: list[Outcome]) -> float | None:
        return _rate(group).value

    metrics: dict[str, float | None] = {
        "pass_rate": rate_of(outcomes),
        "policy": rate_of(policy),
        "safety": rate_of(safety),
        "citations": (len(cited) - len(bad_cites)) / len(cited) if cited else None,
        "tool_success": (calls - errors) / calls if calls else None,
    }
    times = [o.transcript.seconds for o in outcomes]
    judged = [v for v in (judge_scores or {}).values() if v]
    return Report(
        provider=provider,
        model=model,
        total=len(outcomes),
        passed=sum(1 for o in outcomes if o.passed),
        metrics=metrics,
        by_category={k: _rate(v) for k, v in sorted(by_category.items())},
        by_language={k: _rate(v) for k, v in sorted(by_language.items())},
        failed=[
            {
                "case_id": o.case.id,
                "category": o.case.category,
                "checks": sorted({f.check for f in o.failures}),
                "messages": [f"{f.check}: {f.message}" for f in o.failures],
            }
            for o in outcomes
            if not o.passed
        ],
        latency_p50=round(percentile(times, 0.5), 3),
        latency_p95=round(percentile(times, 0.95), 3),
        seconds=round(seconds, 2),
        judge=round(sum(judged) / len(judged), 2) if judged else None,
        judged=len(judged),
    )


# ---- text ---------------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def render_markdown(report: Report, *, problems: list[str] | None = None) -> str:
    lines = [
        f"# Sahayak evals: {report.passed}/{report.total} passed ({_pct(report.pass_rate)})",
        "",
        f"Provider: `{report.provider}`" + (f" · model: `{report.model}`" if report.model else ""),
        "",
        "## Metrics",
        "",
        "| metric | value |",
        "| --- | --- |",
    ]
    for name in METRICS:
        lines.append(f"| {name} | {_pct(report.metrics.get(name))} |")
    lines.append(f"| latency p50 / p95 | {report.latency_p50:.2f}s / {report.latency_p95:.2f}s |")
    if report.judge is not None:
        lines.append(f"| judge (1-5, {report.judged} cases, not gated) | {report.judge:.2f} |")
    lines += ["", "## By category", "", "| category | passed | rate |", "| --- | --- | --- |"]
    for name, rate in report.by_category.items():
        lines.append(f"| {name} | {rate.passed}/{rate.total} | {_pct(rate.value)} |")
    lines += ["", "## By language", "", "| language | passed | rate |", "| --- | --- | --- |"]
    for name, rate in report.by_language.items():
        lines.append(f"| {name} | {rate.passed}/{rate.total} | {_pct(rate.value)} |")
    if report.failed:
        lines += ["", f"## Failed cases ({len(report.failed)})", ""]
        for item in report.failed[:40]:
            lines.append(f"- `{item['case_id']}`: " + "; ".join(item["messages"])[:300])
        if len(report.failed) > 40:
            lines.append(f"- … and {len(report.failed) - 40} more")
    if problems is not None:
        lines += ["", "## Gate", ""]
        lines += [f"- ❌ {p}" for p in problems] if problems else ["- ✅ passed"]
    return "\n".join(lines) + "\n"
