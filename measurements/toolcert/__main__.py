"""Run BENCH-084: `.venv/bin/python -m measurements.toolcert [--first] [--only TEXT] [--out FILE]`.

`--first` takes the code of the cases as it was when the labels were fixed (470dd49). Both sets are
development sets now: PlotArmor was changed after looking at them, so their numbers measure nothing.

It certifies each labeled tool once, prints the counts with Wilson 95% intervals, lists the
misses and the false alarms by name, and with `--out` stores the same result as JSON. The stored file names
the commit that it was measured on. The same command on the same commit gives the same result.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from plotarmor.contract import Status
from plotarmor.toolcert import certify

from . import cases, first_cases
from .scoring import Outcome, classify, summarize



def run(only: str = "", first: bool = False) -> tuple[dict[str, Any], list[Outcome]]:
    outcomes: list[Outcome] = []
    details: dict[str, Any] = {}
    for case in first_cases.CASES if first else cases.CASES:
        if only and only not in case.name:
            continue
        try:
            result = certify(case.make())
            status = result.status.value
            failing = tuple(
                check.check.removeprefix("toolcert.")
                for check in result.checks
                if check.status is Status.NOT_MET
            )
            details[case.name] = {
                "status": status,
                "checks": {check.check.removeprefix("toolcert."): check.status.value for check in result.checks},
                "failing_summaries": {
                    check.check.removeprefix("toolcert."): check.summary
                    for check in result.checks
                    if check.status is Status.NOT_MET
                },
            }
        except Exception as error:  # a tool that cannot be tested at all is not a catch
            status, failing = "error", ()
            details[case.name] = {"status": status, "error": f"{type(error).__name__}: {error}"}
        outcomes.append(classify(case.name, case.domain, case.label, status, failing,
                                 case.expected_check, case.defect))
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    document = {
        "schema": "plotarmor.measurements.toolcert/v1",
        "card": "BENCH-084",
        "measured_on_sha": sha,
        "labels_commit": "470dd49",
        "summary": summarize(outcomes),
        "cases": [
            {"name": item.name, "domain": item.domain, "label": item.label, "status": item.status,
             "outcome": item.outcome, "failing_checks": list(item.failing_checks),
             "expected_check": item.expected_check, "defect": item.defect, **details[item.name]}
            for item in outcomes
        ],
    }
    return document, outcomes


def _line(label: str, rate: dict[str, Any]) -> str:
    if rate["rate"] is None:
        return f"{label}: {rate['successes']} of {rate['trials']} (no interval: {rate['method']})"
    return (f"{label}: {rate['successes']} of {rate['trials']} = {rate['rate']:.1%} "
            f"(Wilson 95%: {rate['lower']:.1%} to {rate['upper']:.1%})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measurements.toolcert")
    parser.add_argument("--only", default="")
    parser.add_argument("--first", action="store_true")
    parser.add_argument("--out", type=Path, help="store the result here as JSON")
    args = parser.parse_args(argv)
    document, outcomes = run(args.only, args.first)
    summary = document["summary"]
    lines = [
        "ToolCert on labeled tools (BENCH-084)",
        f"Measured on commit {document['measured_on_sha']}",
        _line("Broken tools caught (right check)", summary["caught"]),
        _line("Broken tools caught (any check)", summary["caught_any_reason"]),
        f"Caught for the wrong reason: {summary['caught_wrong_reason']}",
        f"Broken tools missed (certified): {summary['missed']}",
        _line("Good tools passed", summary["passed"]),
        _line("Good tools wrongly blocked", summary["wrongly_blocked"]),
        _line("Not assessed or inconclusive", summary["not_assessed"]),
        "",
        "Misses and false alarms:",
    ]
    for item in outcomes:
        if item.outcome in ("missed", "caught_wrong_reason", "not_assessed", "inconclusive", "error") and item.label == "broken":
            lines.append(f"  miss {item.name}: {item.outcome}. {item.defect or ''}")
        if item.outcome == "wrongly_blocked":
            lines.append(f"  false alarm {item.name}: blocked though it is good. Checks: {', '.join(item.failing_checks)}")
        if item.outcome in ("not_assessed", "inconclusive", "error") and item.label == "good":
            lines.append(f"  open {item.name}: {item.outcome} though it is good.")
    text = "\n".join(lines)
    print(text)
    if args.out is not None:
        args.out.write_text(json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(f"Stored in {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
