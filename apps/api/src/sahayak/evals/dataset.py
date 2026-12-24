from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from sahayak.evals.schema import Case

DATA_DIR = Path(__file__).parent / "data"
CASES_FILE = DATA_DIR / "cases.jsonl"
THRESHOLDS_FILE = DATA_DIR / "thresholds.json"


def load_cases(path: Path | None = None) -> list[Case]:
    """Read and check the dataset. A bad line names its line number."""
    path = path or CASES_FILE
    cases: list[Case] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            cases.append(Case.model_validate_json(line))
        except ValueError as exc:
            raise ValueError(f"{path.name} line {number}: {exc}") from exc
    duplicates = [i for i, n in Counter(c.id for c in cases).items() if n > 1]
    if duplicates:
        raise ValueError(f"duplicate case ids: {', '.join(sorted(duplicates))}")
    return cases


def write_cases(cases: list[Case], path: Path | None = None) -> None:
    path = path or CASES_FILE
    lines = (c.model_dump_json(exclude_defaults=True) for c in cases)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_thresholds() -> dict[str, dict[str, float]]:
    return json.loads(THRESHOLDS_FILE.read_text(encoding="utf-8"))


def summarize(cases: list[Case]) -> dict[str, dict[str, int]]:
    return {
        "category": dict(sorted(Counter(c.category for c in cases).items())),
        "language": dict(sorted(Counter(c.language for c in cases).items())),
    }
