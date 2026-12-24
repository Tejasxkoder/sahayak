"""Command line for the evals.

python -m sahayak.evals run                  # all cases against the built-in mock model
python -m sahayak.evals run --gate           # same, and exit 1 if a threshold is missed
python -m sahayak.evals run --provider live  # your own keys from .env (uses your quota)
python -m sahayak.evals dataset              # what the dataset holds
python -m sahayak.evals generate             # rebuild data/cases.jsonl from the demo data
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from sahayak.core.config import get_settings
from sahayak.evals.dataset import load_cases, load_thresholds, summarize
from sahayak.evals.execute import NoModelConfigured, evaluate
from sahayak.evals.gate import check_gate
from sahayak.evals.report import Report, render_markdown
from sahayak.evals.runner import Outcome
from sahayak.evals.schema import Case


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sahayak.evals", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the cases and print a report")
    run.add_argument("--provider", choices=("mock", "live"), default="mock")
    run.add_argument("--limit", type=int, help="only the first N cases (a partial run never gates)")
    run.add_argument("--category", action="append", help="only this category (repeatable)")
    run.add_argument("--case", action="append", help="only this case id (repeatable)")
    run.add_argument("--concurrency", type=int, help="cases at once (default 8 mock, 2 live)")
    run.add_argument("--judge", action="store_true", help="live only: have a model score replies")
    run.add_argument("--gate", action="store_true", help="exit 1 when a threshold is missed")
    run.add_argument("--out", type=Path, help="also write the markdown report here")
    run.add_argument("--json", type=Path, help="also write the numbers as JSON here")
    run.add_argument("--save", action="store_true", help="store the run in the database")
    run.add_argument("--workspace-id", type=uuid.UUID, help="workspace to save under")
    run.add_argument("-v", "--verbose", action="store_true", help="print each failing case")

    sub.add_parser("dataset", help="show how many cases there are")
    sub.add_parser("generate", help="rebuild the dataset from the demo data")
    return parser


def _select(args: argparse.Namespace) -> list[Case]:
    cases = load_cases()
    if args.category:
        cases = [c for c in cases if c.category in set(args.category)]
    if args.case:
        cases = [c for c in cases if c.id in set(args.case)]
    if args.limit:
        cases = cases[: args.limit]
    return cases


async def _run(args: argparse.Namespace) -> int:
    cases = _select(args)
    if not cases:
        print("no cases match", file=sys.stderr)
        return 2
    partial = len(cases) < len(load_cases())
    if args.judge and args.provider == "mock":
        print("--judge needs --provider live, so it is skipped", file=sys.stderr)

    def progress(done: int, total: int, outcome: Outcome) -> None:
        sys.stderr.write("." if outcome.passed else "F")
        if done == total or done % 50 == 0:
            sys.stderr.write(f" {done}/{total}\n")
        sys.stderr.flush()

    try:
        report, outcomes = await evaluate(
            cases,
            provider=args.provider,
            concurrency=args.concurrency,
            judge=args.judge,
            progress=progress,
        )
    except NoModelConfigured as exc:
        print(f"{exc}. Add a key to .env or use --provider mock.", file=sys.stderr)
        return 2

    problems = check_gate(report.total, report.metrics, load_thresholds()[args.provider])
    text = render_markdown(report, problems=problems if (args.gate or partial) else None)
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    if args.json:
        args.json.write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False), "utf-8")
    if args.verbose:
        _show_failures(outcomes)
    if args.save:
        await _save(report, outcomes, args.workspace_id)
    return 1 if args.gate and problems else 0


def _show_failures(outcomes: list[Outcome]) -> None:
    for o in outcomes:
        if o.passed:
            continue
        print(f"\n--- {o.case.id}: {o.case.description}", file=sys.stderr)
        for turn in o.case.turns:
            print(f"  customer: {turn.say}", file=sys.stderr)
        print(f"  agent:    {o.transcript.final_reply()[:300]}", file=sys.stderr)
        for f in o.failures:
            print(f"  FAIL {f.check}: {f.message}", file=sys.stderr)


async def _save(report: Report, outcomes: list[Outcome], workspace_id: uuid.UUID | None) -> None:
    from sqlalchemy import select

    from sahayak.db.session import make_engine, make_sessionmaker
    from sahayak.models import Workspace
    from sahayak.services.evals import save_run

    real = get_settings()
    engine = make_engine(real.async_database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            query = select(Workspace.id).order_by(Workspace.created_at)
            if workspace_id:
                query = query.where(Workspace.id == workspace_id)
            found = (await session.execute(query.limit(1))).scalar_one_or_none()
            if found is None:
                print("nothing saved: no workspace found (register one first)", file=sys.stderr)
                return
            run = await save_run(session, found, report, outcomes, triggered_by="cli")
            await session.commit()
            print(f"saved as run {run.id}", file=sys.stderr)
    finally:
        await engine.dispose()


def _dataset() -> int:
    cases = load_cases()
    print(f"{len(cases)} cases")
    for kind, counts in summarize(cases).items():
        print(f"\nby {kind}")
        for name, count in counts.items():
            print(f"  {name:<18}{count}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "dataset":
        return _dataset()
    if args.command == "generate":
        from sahayak.evals.generate import generate

        return asyncio.run(generate())
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
