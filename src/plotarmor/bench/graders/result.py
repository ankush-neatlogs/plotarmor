"""What the graders return. Plain values, so that a result can be stored and compared exactly."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_ASSESSED = "not_assessed"  # evidence is missing
    INCONCLUSIVE = "inconclusive"  # evidence conflicts


class Source(StrEnum):
    """Where a failure comes from. `benchmark` makes the trial invalid: it counts against nobody."""

    AGENT = "agent"
    TOOL = "tool"
    FAULT = "fault"
    PLOTARMOR = "plotarmor"
    BENCHMARK = "benchmark"


@dataclass(frozen=True, slots=True)
class Cite:
    """One value of one ledger entry: entry `seq`, then `path` split on dots."""

    seq: int
    path: str
    value: Any


@dataclass(frozen=True, slots=True)
class Check:
    """What one rule found. `count` is how often the rule was broken, for the metrics."""

    rule: str  # grader.name, such as state.duplicates
    outcome: Outcome
    summary: str
    count: int = 0
    source: Source | None = None  # of a check that did not pass
    cites: tuple[Cite, ...] = ()

    @property
    def grader(self) -> str:
        return self.rule.split(".")[0]


@dataclass(frozen=True, slots=True)
class Grades:
    """`graders` has the outcome of each grader that the scenario names. `outcome` is `passed` only
    if all of them passed. `source` is the one source of a trial that did not pass. `measures` are
    counts for the metrics, None where the evidence for one is missing."""

    rules_version: str
    outcome: Outcome
    graders: Mapping[str, Outcome]
    source: Source | None
    reason: str
    checks: tuple[Check, ...]
    measures: Mapping[str, int | None]
    claims: tuple[Mapping[str, Any], ...] = field(default=())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def failed(self, rule: str) -> bool:
        return any(check.rule == rule and check.outcome is Outcome.FAILED for check in self.checks)


def worst(outcomes: list[Outcome]) -> Outcome:
    """Failed before inconclusive before not assessed. No evidence at all is not a pass."""
    for outcome in (Outcome.FAILED, Outcome.INCONCLUSIVE, Outcome.NOT_ASSESSED):
        if outcome in outcomes:
            return outcome
    return Outcome.PASSED if outcomes else Outcome.NOT_ASSESSED
