"""Command line entry (design doc §10.3): argparse only.

cli.py parses args and wires the terminal (print + input) to the
driver; it contains no routing, prompt, or run logic. One
subcommand today:

    validation-agent test [--pack-root .] [--yes] [--run-id ID]

Flow B: run the generated suite under output/automation, triage
failures, regenerate test bugs (reviewed before rerun), and stop
at a human checkpoint on a DUT bug, an environment problem, or a
test bug that hit the triage attempt cap. Exit code is 0 only
when the suite really passed; a checkpoint approve that
acknowledges a DUT bug still exits 1 — the tests failed.
"""

import argparse
import sys
from pathlib import Path

from validation_agent.config import load_settings
from validation_agent.driver import run_test


def _decide(payload: dict) -> dict:
    """Terminal side of a human checkpoint: show the verdict the
    person is deciding on, read approve / redo / stop."""
    print(f"\nHuman checkpoint at step: {payload.get('step')}")
    print(payload.get("summary", ""))
    triage = payload.get("triage")
    if triage:
        print(
            f"Triage verdict: {triage['verdict']} "
            f"on {triage['target']}\n  {triage['feedback']}"
        )
        if triage.get("report_path"):
            print(f"  report: {triage['report_path']}")
    results = payload.get("test_results")
    if results:
        print(
            f"Test run: {results.get('summary', '')} "
            f"(log: {results.get('log_path', '')})"
        )
    if payload.get("report_path"):
        print(f"Step report: {payload['report_path']}")
    while True:
        answer = input(
            "Decision [approve / redo / stop]: "
        ).strip().lower()
        if answer in ("approve", "stop"):
            return {"decision": answer}
        if answer == "redo":
            direction = input("Redo direction: ").strip()
            if direction:
                return {"decision": "redo", "direction": direction}
            print("Redo needs a direction.")
            continue
        print("Please answer approve, redo, or stop.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="validation-agent")
    subparsers = parser.add_subparsers(dest="command", required=True)
    test_parser = subparsers.add_parser(
        "test",
        help="Flow B: run the generated pytest suite and triage "
        "failures",
    )
    test_parser.add_argument(
        "--pack-root",
        default=".",
        help="pack directory holding input/ and output/ "
        "(default: current directory)",
    )
    test_parser.add_argument(
        "--yes",
        action="store_true",
        help="skip human checkpoints (CI): a DUT/environment "
        "verdict or a capped test bug ends the run failed "
        "instead of waiting for a person",
    )
    test_parser.add_argument(
        "--run-id",
        default="test",
        help="checkpoint thread id for this run (default: test)",
    )
    test_parser.add_argument(
        "--skills-dir",
        default="skills",
        help="skills directory (default: skills)",
    )
    test_parser.add_argument(
        "--env",
        default=None,
        help="path to .env (default: .env in the current "
        "directory, via python-dotenv)",
    )
    args = parser.parse_args(argv)

    if args.command == "test":
        settings = load_settings(
            Path(args.env) if args.env else None
        )
        result = run_test(
            settings,
            Path(args.pack_root),
            run_id=args.run_id,
            decide=_decide,
            skills_dir=Path(args.skills_dir),
            skip_checkpoints=args.yes,
        )
        results = result.get("test_results") or {}
        print(
            f"Run finished at {result.get('current_step')!r}: "
            f"{results.get('summary', 'no test run recorded')}"
        )
        passed = (
            result.get("current_step") == "done"
            and results.get("passed") is True
        )
        return 0 if passed else 1
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
