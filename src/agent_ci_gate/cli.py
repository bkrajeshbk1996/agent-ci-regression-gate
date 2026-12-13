from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .core import compare, load_baseline, markdown_report, parse_trace


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-ci-gate",
        description="Compare agent/LLM traces with a committed CI baseline.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command, trace_help in (
        ("check", "Trace JSONL or OpenTelemetry JSON export from the PR run"),
        ("replay", "Saved local trace fixture to replay (no hosted service required)"),
    ):
        check = subparsers.add_parser(command, help=f"Compare a trace: {trace_help}")
        check.add_argument(
            "--trace",
            required=True,
            type=Path,
            help="JSONL trace or OpenTelemetry JSON export",
        )
        check.add_argument(
            "--baseline",
            required=True,
            type=Path,
            help="Committed baseline JSON",
        )
        check.add_argument(
            "--report",
            type=Path,
            help="Write the Markdown report to this path (stdout by default)",
        )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        baseline_runs, pricing, thresholds = load_baseline(args.baseline)
        current_runs = parse_trace(args.trace)
        result = compare(baseline_runs, current_runs, pricing, thresholds)
        report = markdown_report(result)
        if args.report:
            args.report.write_text(report, encoding="utf-8")
        else:
            sys.stdout.write(report)
        return 0 if result.passed else 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"agent-ci-gate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
