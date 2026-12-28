"""Candidate against baseline over paired runs, with the scenario as the unit of evidence.

Runs of one scenario resemble each other, whichever agent made them, so agents and repeats
are averaged within a scenario before anything is compared. More repeats make a scenario's
value steadier; only more scenarios are more evidence.
"""

from __future__ import annotations

import math
import random
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from ._base import (
    MINIMUM_RUNS,
    MINIMUM_SCENARIOS,
    OVER_SCENARIOS,
    ROUNDING,
    Cells,
    Measurement,
    NotEnoughData,
    RefusalReason,
    _by_key,
    _confidence,
    _finite,
    _fsum,
    _group,
    _interval_over_scenarios,
    _mean,
    _minimum,
    _scenario_means,
    _uneven_or_few,
    _variance,
)

# Above this the sign patterns are drawn at random, since there are too many to count.
EXACT_SIGN_FLIP_SCENARIOS = 30
SIGN_FLIP_DRAWS = 20_000
SIGN_FLIP_SEED = 20261228

# Two sign patterns whose sums differ by less than this share of the largest possible sum are a tie.
_TIE = 1e-9


@dataclass(frozen=True, slots=True)
class Interval:
    """An estimate with a two-sided interval over scenarios. `no_change` is 0 for a difference, 1 for a ratio.

    The interval reaches further on the side to which the scenarios are skewed, so the estimate
    is seldom in its middle. It holds `no_change` whenever the p-value of the comparison is not
    below one minus the confidence, so the two never disagree about a change that was shown.
    """

    estimate: float
    lower: float
    upper: float
    confidence: float
    scenarios: int
    method: str
    no_change: float


@dataclass(frozen=True, slots=True)
class Comparison:
    """Candidate against baseline for one measure, over paired runs.

    `baseline` and `candidate` are each side's mean over the scenarios. They are shown beside
    the estimate. For a ratio, `candidate / baseline` is the ratio of the totals, which is not
    the estimate: the estimate is the typical ratio of a scenario.
    """

    measure: str
    baseline: float
    candidate: float
    interval: Interval
    p_value: float
    p_value_method: str
    scenarios: int
    agents: int
    pairs: int

    @property
    def estimate(self) -> float:
        return self.interval.estimate


def paired_difference(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = MINIMUM_SCENARIOS,
) -> Comparison | NotEnoughData:
    """Return the mean of candidate minus baseline over scenarios, with a t interval.

    For 0-or-1 outcomes this is the difference of two rates, as a share between -1 and 1.
    """

    paired = _paired(baseline, candidate, confidence, minimum_scenarios)
    if isinstance(paired, NotEnoughData):
        return paired
    before = _scenario_means(paired[0])
    after = _scenario_means(paired[1])
    values = [_finite(new - old) for old, new in zip(before, after, strict=True)]
    rounding = ROUNDING * max(abs(value) for value in (*before, *after))
    measure = "candidate minus baseline, mean over scenarios"
    return _comparison(measure, paired[0], before, after, values, rounding, confidence)


def paired_ratio(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = MINIMUM_SCENARIOS,
) -> Comparison | NotEnoughData:
    """Return the typical ratio of candidate to baseline in a scenario, with an interval. For costs and times.

    The ratio of the two means is taken in each scenario, and the t interval is made on its
    logarithm, which suits skewed values. The estimate is the geometric mean of the scenarios'
    ratios: each scenario counts the same, however expensive it is.
    """

    paired = _paired(baseline, candidate, confidence, minimum_scenarios)
    if isinstance(paired, NotEnoughData):
        return paired
    if any(value < 0 for side in paired for agents in side.values() for found in agents.values() for value in found):
        raise ValueError("a ratio needs values that are not negative, such as a cost or a time")
    before = _scenario_means(paired[0])
    after = _scenario_means(paired[1])
    empty = sum(1 for old, new in zip(before, after, strict=True) if old == 0 or new == 0)
    if empty:
        return NotEnoughData(
            RefusalReason.NOT_POSITIVE,
            f"{empty} of {len(before)} scenarios have a mean of zero on one side, and a ratio to or from zero has "
            "no meaning. Compare the difference.",
            available=len(before),
        )
    logs = [math.log(new) - math.log(old) for old, new in zip(before, after, strict=True)]
    measure = "candidate divided by baseline, geometric mean over scenarios"
    result = _comparison(measure, paired[0], before, after, logs, ROUNDING, confidence, math.exp)
    if isinstance(result, NotEnoughData):
        return result
    on_log = result.interval
    interval = Interval(
        _finite(math.exp(on_log.estimate)),
        _finite(math.exp(on_log.lower)),
        _finite(math.exp(on_log.upper)),
        confidence,
        on_log.scenarios,
        f"{OVER_SCENARIOS}, on the logarithm of each scenario's ratio",
        1.0,
    )
    return Comparison(
        result.measure,
        result.baseline,
        result.candidate,
        interval,
        result.p_value,
        result.p_value_method,
        result.scenarios,
        result.agents,
        result.pairs,
    )


def paired_variance_change(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = MINIMUM_SCENARIOS,
) -> Comparison | NotEnoughData:
    """Return the change in the variance over repeats, candidate minus baseline, with a t interval.

    The variance is taken over the repeats of one agent on one scenario, and averaged in the
    scenario. It is in the square of the values' unit.
    """

    return _variance_change(baseline, candidate, confidence, minimum_scenarios, 1.0, "variance over repeats")


def paired_disagreement_change(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = MINIMUM_SCENARIOS,
) -> Comparison | NotEnoughData:
    """Return the change in the chance that two repeats end differently, for 0-or-1 outcomes.

    For an outcome that is 0 or 1 this chance is twice the variance over the repeats.
    """

    return _variance_change(
        baseline, candidate, confidence, minimum_scenarios, 2.0, "chance that two repeats end differently"
    )


def by_agent(
    compare: Callable[..., Comparison | NotEnoughData],
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = MINIMUM_SCENARIOS,
) -> dict[str, Comparison | NotEnoughData]:
    """Make the same comparison for each agent alone. It is shown beside the main one and decides nothing."""

    before = tuple(baseline)
    after = tuple(candidate)
    return {
        agent: compare(
            (run for run in before if run.agent == agent),
            (run for run in after if run.agent == agent),
            confidence=confidence,
            minimum_scenarios=minimum_scenarios,
        )
        for agent in sorted({run.agent for run in (*before, *after)})
    }


def _paired(
    baseline: Iterable[Measurement], candidate: Iterable[Measurement], confidence: float, minimum_scenarios: int
) -> tuple[Cells, Cells] | NotEnoughData:
    _confidence(confidence)
    _minimum(minimum_scenarios, MINIMUM_SCENARIOS, "minimum_scenarios")
    before = _by_key(baseline, "baseline")
    after = _by_key(candidate, "candidate")
    if not before and not after:
        return NotEnoughData(RefusalReason.NO_RUNS, "There are no runs to compare.", available=0)
    missing = tuple(sorted(before.keys() ^ after.keys(), key=repr))
    if missing:
        # A pair with half missing is never dropped: dropping it would choose which runs count.
        return NotEnoughData(
            RefusalReason.MISSING_PAIRS,
            f"{len(after.keys() - before.keys())} runs have no baseline and {len(before.keys() - after.keys())} "
            "have no candidate. Run the missing halves; a pair is never dropped.",
            number_needed=len(missing),
            available=len(before.keys() & after.keys()),
            missing=missing,
        )
    cells = _group(before)
    refusal = _uneven_or_few(cells, minimum_scenarios, "")
    return (cells, _group(after)) if refusal is None else refusal


def _comparison(
    measure: str,
    cells: Cells,
    before: Sequence[float],
    after: Sequence[float],
    values: Sequence[float],
    rounding: float,
    confidence: float,
    shown: Callable[[float], float] = float,
) -> Comparison | NotEnoughData:
    """Make the interval and the p-value from one value for each scenario. `shown` turns a value into what is reported."""

    count = len(values)
    if max(values) - min(values) <= rounding:
        return NotEnoughData(
            RefusalReason.NO_SPREAD,
            f"All {count} scenarios give the same value, {shown(_mean(values)):.6g}, for {measure}. With no spread between "
            "scenarios there is nothing to make an interval from. State the value as what was seen, not as a result.",
            available=count,
        )
    lower, upper = _interval_over_scenarios(values, confidence)
    p_value, method = _sign_flip_p_value(values)
    if p_value >= 1 - confidence:
        # The sign flip assumes less than the interval does. Where it cannot rule out no change, the interval does not.
        lower, upper = min(lower, 0.0), max(upper, 0.0)
    interval = Interval(_mean(values), lower, upper, confidence, count, OVER_SCENARIOS, 0.0)
    agents = len(next(iter(cells.values())))
    pairs = sum(len(found) for scenario in cells.values() for found in scenario.values())
    return Comparison(measure, _mean(before), _mean(after), interval, p_value, method, count, agents, pairs)


def _variance_change(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    confidence: float,
    minimum_scenarios: int,
    factor: float,
    name: str,
) -> Comparison | NotEnoughData:
    paired = _paired(baseline, candidate, confidence, minimum_scenarios)
    if isinstance(paired, NotEnoughData):
        return paired
    repeats = [found for side in paired for agents in side.values() for found in agents.values()]
    if factor != 1 and any(value not in (0, 1) for found in repeats for value in found):
        raise ValueError("each value must be 1.0 or 0.0: this compares how often two repeats end differently")
    single = sum(1 for found in repeats if len(found) < MINIMUM_RUNS) // 2
    if single:
        return NotEnoughData(
            RefusalReason.ONE_RUN,
            f"{single} of {len(repeats) // 2} pairs of agent and scenario have one run on each side. One run has no "
            "variance: run each at least twice.",
            number_needed=single,
            available=len(repeats) // 2 - single,
        )
    before, after = (
        [_mean([factor * _variance(found) for found in agents.values()]) for agents in side.values()] for side in paired
    )
    values = [_finite(new - old) for old, new in zip(before, after, strict=True)]
    # A variance is rounded in proportion to the size of the values times their spread.
    largest = max(abs(value) for found in repeats for value in found)
    rounding = ROUNDING * factor * largest * math.sqrt(max(*before, *after) / factor)
    return _comparison(f"candidate minus baseline, {name}", paired[0], before, after, values, rounding, confidence)


def _sign_flip_p_value(values: Sequence[float]) -> tuple[float, str]:
    """Return the two-sided p-value of the mean when each scenario's sign may be flipped.

    If the candidate changed nothing, a scenario's value is as likely to be above zero as below.
    """

    observed = abs(_fsum(values))
    tolerance = _TIE * _fsum(abs(value) for value in values)
    threshold = observed - tolerance
    if threshold <= 0:
        # The values cancel, so every pattern is at least as far from zero as the observed one.
        return 1.0, "sign flip of scenarios, every pattern counted"
    # A scenario with a value of zero is the same under both signs, and leaves the share unchanged.
    moving = [value for value in values if value != 0]
    if len(moving) > EXACT_SIGN_FLIP_SCENARIOS:
        rng = random.Random(SIGN_FLIP_SEED)
        extreme = 0
        for _ in range(SIGN_FLIP_DRAWS):
            total = _fsum(value if rng.random() < 0.5 else -value for value in moving)
            extreme += abs(total) >= threshold
        # The observed pattern is one of the patterns, which keeps the value from being too small.
        method = f"sign flip of scenarios, {SIGN_FLIP_DRAWS} random patterns, seed {SIGN_FLIP_SEED}"
        return (extreme + 1) / (SIGN_FLIP_DRAWS + 1), method
    # Every pattern is counted. The sums of each half are listed, and for each sum of the first
    # half the sums of the second that carry it past the observed one are counted in order.
    half = len(moving) // 2
    left = _signed_sums(moving[:half])
    right = sorted(_signed_sums(moving[half:]))
    extreme = 0
    for partial in left:
        extreme += len(right) - bisect_left(right, threshold - partial)
        extreme += bisect_right(right, -threshold - partial)
    return extreme / 2 ** len(moving), "sign flip of scenarios, every pattern counted"


def _signed_sums(values: Sequence[float]) -> list[float]:
    sums = [0.0]
    for value in values:
        sums = [partial + value for partial in sums] + [partial - value for partial in sums]
    return sums
