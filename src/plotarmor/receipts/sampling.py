"""Which production runs get receipts. Anyone with the rule and the list of runs gets the same answer."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass

from plotarmor.contract import ContractError
from plotarmor.schema import Coverage, Record, sha256_of
from plotarmor.schema.base import Positive, Sha256


@dataclass(frozen=True, slots=True)
class SamplingRule(Record):
    """Set by the owner before the window opens. `salt` is any text that the agent cannot see, so
    nobody can choose a run id that is never checked.

    The runs of a window are put in the order of sha256(salt, newline, run id). The sample is the
    first `per_10000` of the range of the hash, and at least the first `minimum` runs.
    """

    salt: str
    per_10000: int
    minimum: Positive

    def validate(self) -> None:
        if self.per_10000 > 10_000:
            raise ContractError("per_10000", "must be at most 10000")

    def _place(self, run_id: str) -> str:
        return hashlib.sha256(f"{self.salt}\n{run_id}".encode()).hexdigest()

    def due(self, run_id: str) -> bool:
        """Known as soon as the run ends. `sample` may add runs when the window closes, to reach the
        minimum, and never takes one away."""
        return int(self._place(run_id), 16) * 10_000 < self.per_10000 << 256

    def sample(self, run_ids: Iterable[str], high_risk: Iterable[str] = ()) -> Sample:
        """`run_ids` are all covered runs of the window. `high_risk` are those in which a tool of a
        high risk claim type was called. They are checked too, and listed apart, because they would
        make the sample look worse or better than the window."""
        covered = sorted(set(run_ids), key=lambda run_id: (self._place(run_id), run_id))
        count = max(sum(map(self.due, covered)), min(self.minimum, len(covered)))
        chosen, risky = covered[:count], set(high_risk)
        if not risky <= set(covered):
            raise ContractError("high_risk", "names a run that is not covered")
        return Sample(
            self, len(covered), sha256_of(sorted(covered)), tuple(chosen), tuple(sorted(risky - set(chosen)))
        )


@dataclass(frozen=True, slots=True)
class Sample(Record):
    """Which runs were due. To check it, call `rule.sample` with the same runs and compare."""

    rule: SamplingRule
    covered_runs: int
    covered_sha256: Sha256  # of the sorted list of run ids
    run_ids: tuple[str, ...]
    high_risk_run_ids: tuple[str, ...] = ()

    def validate(self) -> None:
        if len(self.run_ids) < min(self.rule.minimum, self.covered_runs):
            raise ContractError("run_ids", "are fewer than the minimum")

    @property
    def due(self) -> tuple[str, ...]:
        return (*self.run_ids, *self.high_risk_run_ids)

    def coverage(self, total_runs: int | None) -> Coverage:
        """For an Assessment. `total_runs` comes from a source other than PlotArmor."""
        rule = self.rule
        text = f"runs/1: {rule.per_10000} of 10000 by sha256, at least {rule.minimum}. Rule {rule.digest()}"
        return Coverage(total_runs, self.covered_runs, len(self.run_ids), rule.minimum, text)
