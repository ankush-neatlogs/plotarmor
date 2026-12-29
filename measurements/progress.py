"""How much of a plan has run. This is no result: a report compares a benchmark only when it is complete.

    python -m measurements.progress --ext FOLDER

FOLDER holds the runs, as for measurements/start.py. A run that the provider broke does not count.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from measurements import plans
from measurements.acid_bench import attempts
from measurements.plans import Plan
from measurements.tau2.report import BROKEN


def finished(plan: Plan, ext: Path) -> tuple[int, int]:
    """The finished runs without PlotArmor and with it."""
    folder = ext / plan.own["folder"]
    count = {"saferetry": _saferetry, "acid_bench": _acid_bench, "tau2": _tau2}[plan.benchmark]
    return count(plan, folder, "raw"), count(plan, folder, plan.own.get("guard_file", "guard"))


def _saferetry(plan: Plan, folder: Path, side: str) -> int:
    file = folder / f"{side}.jsonl"
    # A run that was cut off in the middle of its line has not finished.
    return sum(line.endswith("}\n") for line in _lines(file))


def _acid_bench(plan: Plan, folder: Path, side: str) -> int:
    arm = folder / "runs" / plan.model / ("plain" if side == "raw" else f"guard-v{plan.settings['declarations']}")
    return sum(attempts.is_completed(log) for log in arm.glob("r*/logs/*/*"))


def _tau2(plan: Plan, folder: Path, side: str) -> int:
    count = 0
    for domain in plan.settings["tasks"]:
        file = folder / "simulations" / f"{domain}-{side}" / "results.json"
        if file.is_file():
            runs = json.loads(file.read_text(encoding="utf-8"))["simulations"]
            count += sum(run["termination_reason"] not in BROKEN for run in runs)
    return count


def _lines(file: Path) -> list[str]:
    return file.read_text(encoding="utf-8").splitlines(keepends=True) if file.is_file() else []


def said(plan: Plan, ext: Path) -> str:
    raw, guard = finished(plan, ext)
    whole = plan.settings["runs_a_side"]
    state = "complete, so its report can compare it" if raw == guard == whole else "NOT COMPLETE, and no result"
    return (
        f"{plan.benchmark}, {plan.model}: {raw} of {whole} runs without PlotArmor, {guard} of {whole} with it. {state}"
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ext", type=Path, required=True)
    args = parser.parse_args(argv)
    for plan in plans.load():
        if not plan.first:
            print(said(plan, args.ext))


if __name__ == "__main__":
    main()
