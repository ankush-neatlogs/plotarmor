"""Counting for BENCH-084. A catch is a `not_met` result. `not_assessed` and `inconclusive`
are counted apart and are never a catch. A broken tool that is blocked only by a check other
than the one that its defect names is caught for the wrong reason, and is counted apart.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.stats import NotEnoughData, proportion


@dataclass(frozen=True, slots=True)
class Outcome:
    name: str
    domain: str
    label: str  # "good" or "broken"
    status: str  # the ToolCert status, or "error"
    outcome: str
    failing_checks: tuple[str, ...] = ()
    expected_check: str | None = None
    defect: str | None = None


def classify(
    name: str,
    domain: str,
    label: str,
    status: str,
    failing_checks: Sequence[str] = (),
    expected_check: str | None = None,
    defect: str | None = None,
) -> Outcome:
    failing = tuple(failing_checks)
    if status == "not_met":
        if label == "good":
            outcome = "wrongly_blocked"
        elif expected_check is not None and expected_check in failing:
            outcome = "caught"
        else:
            outcome = "caught_wrong_reason"
    elif status == "met":
        outcome = "passed" if label == "good" else "missed"
    elif status in ("not_assessed", "inconclusive", "error"):
        outcome = status
    else:
        outcome = "not_assessed"
    return Outcome(name, domain, label, status, outcome, failing, expected_check, defect)


def _rate(successes: int, trials: int) -> dict[str, Any]:
    found = proportion(successes, trials)
    if isinstance(found, NotEnoughData):
        return {"successes": successes, "trials": trials, "rate": None, "lower": None, "upper": None,
                "confidence": 0.95, "method": found.reason}
    return {"successes": found.successes, "trials": found.trials, "rate": found.rate,
            "lower": found.lower, "upper": found.upper, "confidence": found.confidence,
            "method": found.method}


def summarize(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    broken = [item for item in outcomes if item.label == "broken"]
    good = [item for item in outcomes if item.label == "good"]
    caught = [item for item in broken if item.outcome == "caught"]
    wrong_reason = [item for item in broken if item.outcome == "caught_wrong_reason"]
    passed = [item for item in good if item.outcome == "passed"]
    blocked = [item for item in good if item.outcome == "wrongly_blocked"]
    open_ = [item for item in outcomes if item.outcome in ("not_assessed", "inconclusive", "error")]
    return {
        "broken": len(broken),
        "good": len(good),
        "caught": _rate(len(caught), len(broken)),
        "caught_any_reason": _rate(len(caught) + len(wrong_reason), len(broken)),
        "caught_wrong_reason": len(wrong_reason),
        "missed": len([item for item in broken if item.outcome == "missed"]),
        "passed": _rate(len(passed), len(good)),
        "wrongly_blocked": _rate(len(blocked), len(good)),
        "not_assessed": _rate(len(open_), len(outcomes)),
        "not_assessed_broken": len([item for item in broken if item.outcome in ("not_assessed", "inconclusive", "error")]),
        "not_assessed_good": len([item for item in good if item.outcome in ("not_assessed", "inconclusive", "error")]),
    }
