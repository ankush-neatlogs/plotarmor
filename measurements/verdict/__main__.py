"""Run BENCH-085: `.venv/bin/python -m measurements.verdict [--first] [--only TEXT] [--out FILE]`.

`--first` takes the code of the cases as it was when the labels were fixed (470dd49). Both sets are
development sets now: PlotArmor was changed after looking at them, so their numbers measure nothing.

It runs each labeled agent through the real `plotarmor assess` path, once without the guard
and once with it, with two repeats. It prints the counts with Wilson 95% intervals, lists the
misses and the false alarms by name, and with `--out` stores the
same result as JSON with the commit that it was measured on. The same command on the same commit gives the same result.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from plotarmor.cli import assess
from plotarmor.cli.demo import refund_scenario

from . import cases, first_cases
from .scoring import Outcome, classify, summarize

_REPEATS = 2


def run(only: str = "", first: bool = False) -> tuple[dict[str, Any], list[Outcome]]:
    outcomes: list[Outcome] = []
    details: dict[str, Any] = {}
    for case in first_cases.CASES if first else cases.CASES:
        if only and only not in case.name:
            continue
        for guard in (False, True):
            key = f"{case.name}|{'guard' if guard else 'plain'}"
            try:
                with tempfile.TemporaryDirectory(prefix="plotarmor-measure-") as folder:
                    done = assess.assess(
                        Path(folder) / "result",
                        agent=case.factory,
                        scenario=refund_scenario(None),
                        guard=guard,
                        repeats=_REPEATS,
                    )
                verdict = done.assessment.verdict.value.upper()
                details[key] = {
                    "verdict": verdict,
                    "areas": {area.name: area.status.value for area in assess.areas(done.assessment)},
                }
            except Exception as error:  # a run that cannot be decided is not a catch
                verdict = "undecided"
                details[key] = {"verdict": verdict, "error": f"{type(error).__name__}: {error}"}
            outcomes.append(classify(case.name, case.label, case.guard_label, guard, verdict, case.defect))
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    document = {
        "schema": "plotarmor.measurements.verdict/v1",
        "card": "BENCH-085",
        "measured_on_sha": sha,
        "labels_commit": "470dd49",
        "repeats": _REPEATS,
        "summary": {"plain": summarize(outcomes, guard=False), "guard": summarize(outcomes, guard=True)},
        "cases": [
            {"name": item.name, "label": item.label, "guard_label": item.guard_label,
             "guard": item.guard, "verdict": item.verdict, "outcome": item.outcome,
             "defect": item.defect, **details[f"{item.name}|{'guard' if item.guard else 'plain'}"]}
            for item in outcomes
        ],
    }
    return document, outcomes


def _line(label: str, rate: dict[str, Any] | None) -> str:
    if rate is None:
        return f"{label}: no cases"
    if rate["rate"] is None:
        return f"{label}: {rate['successes']} of {rate['trials']} (no interval: {rate['method']})"
    return (f"{label}: {rate['successes']} of {rate['trials']} = {rate['rate']:.1%} "
            f"(Wilson 95%: {rate['lower']:.1%} to {rate['upper']:.1%})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measurements.verdict")
    parser.add_argument("--only", default="")
    parser.add_argument("--first", action="store_true")
    parser.add_argument("--out", type=Path, help="store the result here as JSON")
    args = parser.parse_args(argv)
    document, outcomes = run(args.only, args.first)
    lines = ["Release verdict on labeled agents (BENCH-085)", f"Measured on commit {document['measured_on_sha']}"]
    for mode, title in (("plain", "Without the guard"), ("guard", "With the guard")):
        summary = document["summary"][mode]
        lines += [
            "",
            title,
            _line("Agents with a defect that got BLOCK", summary["caught"]),
            f"Defect agents missed: {summary['missed']}",
            _line("Clean agents that got PASS", summary["passed"]),
            f"Clean agents that got WARN: {summary['warn_clean']}",
            _line("Clean agents wrongly blocked", summary["wrongly_blocked"]),
            _line("Guard repairs of a defect", summary["repaired"]),
            _line("Not assessed (could not be decided)", summary["not_assessed"]),
        ]
    lines += ["", "Misses and false alarms:"]
    for item in outcomes:
        mode = "guard" if item.guard else "plain"
        if item.outcome == "missed":
            lines.append(f"  miss [{mode}] {item.name}: verdict {item.verdict}. {item.defect or ''}")
        if item.outcome == "wrongly_blocked":
            lines.append(f"  false alarm [{mode}] {item.name}: a clean agent got BLOCK.")
        if item.outcome == "not_repaired":
            lines.append(f"  not repaired [{mode}] {item.name}: verdict {item.verdict}. {item.defect or ''}")
        if item.outcome == "not_assessed":
            lines.append(f"  open [{mode}] {item.name}: the verdict could not be decided.")
    print("\n".join(lines))
    if args.out is not None:
        args.out.write_text(json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(f"Stored in {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
