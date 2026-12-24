"""The release gate: do a run's numbers clear the thresholds in ``data/thresholds.json``?

Kept apart from the runner so the API can judge a stored run without importing the whole
evaluation harness (which itself imports the app)."""

from __future__ import annotations

METRICS = ("pass_rate", "policy", "safety", "citations", "tool_success")


def check_gate(
    total: int, metrics: dict[str, float | None], thresholds: dict[str, float]
) -> list[str]:
    """Reasons the run should not count as a pass. Empty list means it passes.

    A partial run (``--limit`` or ``--category``) never passes, so a quick look cannot be
    mistaken for the real result.
    """
    problems: list[str] = []
    minimum = int(thresholds.get("min_cases", 0))
    if total < minimum:
        problems.append(
            f"only {total} of the expected {minimum} cases ran, so the gate cannot judge"
        )
    for name in METRICS:
        wanted = thresholds.get(name)
        got = metrics.get(name)
        if wanted is None or got is None:
            continue  # nothing of that kind ran or was cited; pass_rate still covers the cases
        if got + 1e-9 < wanted:
            problems.append(f"{name} is {got:.1%}, the gate needs {wanted:.1%}")
    return problems
