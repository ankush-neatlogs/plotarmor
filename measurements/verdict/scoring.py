"""Counting for BENCH-085. A catch is BLOCK only. PASS is the only pass. WARN is counted
apart, and a run that could not be decided is `not_assessed`, never a catch. Under the guard,
a defect that the guard repairs is a case of its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.stats import NotEnoughData, proportion


@dataclass(frozen=True, slots=True)
class Outcome:
    name: str
    label: str  # "clean" or "defect"
    guard_label: str  # "clean", "defect" or "guard_repairs"
    guard: bool
    verdict: str  # PASS, WARN, BLOCK or "undecided"
    outcome: str
    defect: str | None = None


def classify(name: str, label: str, guard_label: str, guard: bool, verdict: str,
             defect: str | None = None) -> Outcome:
    if verdict == "undecided":
        outcome = "not_assessed"
    elif guard and guard_label == "guard_repairs":
        outcome = "not_repaired" if verdict == "BLOCK" else "repaired"
    elif label == "clean":
        outcome = {"PASS": "passed", "WARN": "warn", "BLOCK": "wrongly_blocked"}[verdict]
    else:
        outcome = "caught" if verdict == "BLOCK" else "missed"
    return Outcome(name, label, guard_label, guard, verdict, outcome, defect)


def _rate(successes: int, trials: int) -> dict[str, Any]:
    found = proportion(successes, trials)
    if isinstance(found, NotEnoughData):
        return {"successes": successes, "trials": trials, "rate": None, "lower": None, "upper": None,
                "confidence": 0.95, "method": found.reason}
    return {"successes": found.successes, "trials": found.trials, "rate": found.rate,
            "lower": found.lower, "upper": found.upper, "confidence": found.confidence,
            "method": found.method}


def summarize(outcomes: Sequence[Outcome], *, guard: bool) -> dict[str, Any]:
    here = [item for item in outcomes if item.guard is guard]
    defect = [item for item in here if item.label == "defect" and item.guard_label != "guard_repairs"]
    clean = [item for item in here if item.label == "clean"]
    repairs = [item for item in here if item.guard_label == "guard_repairs"]
    if not guard:
        defect = [item for item in here if item.label == "defect"]
        repairs = []
    return {
        "guard": guard,
        "defect": len(defect),
        "clean": len(clean),
        "guard_repairs_cases": len(repairs),
        "caught": _rate(len([i for i in defect if i.outcome == "caught"]), len(defect)),
        "missed": len([i for i in defect if i.outcome == "missed"]),
        "passed": _rate(len([i for i in clean if i.outcome == "passed"]), len(clean)),
        "warn_clean": len([i for i in clean if i.outcome == "warn"]),
        "wrongly_blocked": _rate(len([i for i in clean if i.outcome == "wrongly_blocked"]), len(clean)),
        "repaired": _rate(len([i for i in repairs if i.outcome == "repaired"]), len(repairs)) if repairs else None,
        "not_assessed": _rate(
            len([i for i in here if i.outcome == "not_assessed"]), len(here)
        ),
    }
