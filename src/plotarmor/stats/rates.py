"""Rates and repeated values of one side: how often, with what interval, or why not."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import NormalDist

from ._base import (
    MINIMUM_RUNS,
    MINIMUM_SCENARIOS,
    OVER_SCENARIOS,
    ROUNDING,
    Measurement,
    NotEnoughData,
    _by_key,
    _confidence,
    _count,
    _finite,
    _fsum,
    _group,
    _interval_over_scenarios,
    _mean,
    _minimum,
    _number,
    _percent,
    _quantile,
    _scenario_means,
    _too_few_runs,
    _uneven_or_few,
    _wilson,
)

_OVER_TRIALS = "Wilson score interval over the trials, because every scenario gave the same rate"


@dataclass(frozen=True, slots=True)
class Proportion:
    """A share of independent trials, with its count and its Wilson interval."""

    successes: int
    trials: int
    rate: float
    lower: float
    upper: float
    confidence: float
    method: str = "Wilson score interval; the trials are taken to be independent"


@dataclass(frozen=True, slots=True)
class EventRate:
    """How often something happened in trials that are grouped in scenarios.

    `rate` is the mean over the scenarios, each counting the same. With no event, `upper` is
    the bound if trials of one scenario always end alike, and `bound_if_independent` is the
    bound if all trials are independent. The truth is between them. With an event in every
    trial the same holds for `lower`. Both are one-sided. Otherwise `lower` and `upper` are a
    two-sided interval over the scenarios.
    """

    events: int
    trials: int
    scenarios: int
    scenarios_with_events: int
    rate: float
    lower: float
    upper: float
    confidence: float
    bound_if_independent: float | None
    method: str

    @property
    def sentence(self) -> str:
        level = f"{self.confidence:.0%}"
        where = f"{self.scenarios} scenario{'' if self.scenarios == 1 else 's'}"
        if self.bound_if_independent is None:
            made = (
                "Every scenario gave the same rate, so the interval is made from the trials, as if they were independent."
                if self.method == _OVER_TRIALS
                else "Trials of one scenario resemble each other, so the interval is made from the scenarios, not "
                "from the trials."
            )
            return (
                f"{self.events} of {self.trials} trials, in {self.scenarios_with_events} of {where}. The rate over "
                f"the scenarios is {_percent(self.rate)}, and its {level} interval is {_percent(self.lower)} to "
                f"{_percent(self.upper)}. {made}"
            )
        if self.events == 0:
            never, side, cautious = "never", "below", self.upper
        else:
            never, side, cautious = "always", "above", self.lower
        return (
            f"{self.events} of {self.trials} trials in {where}. This does not show that it {never} happens. "
            f"With {level} confidence the true rate is {side} {_percent(self.bound_if_independent)} if all trials "
            f"are independent, and {side} {_percent(cautious)} if trials of one scenario always end alike. "
            "The truth is between the two. More repeats move only the first number; more scenarios move both."
        )


@dataclass(frozen=True, slots=True)
class SpreadSummary:
    """Median and quantiles of at least two repeated values."""

    n: int
    median: float
    lower_quantile: float
    upper_quantile: float
    relative_spread: float | None


def proportion(
    successes: int, trials: int, *, confidence: float = 0.95, minimum_trials: int = MINIMUM_RUNS
) -> Proportion | NotEnoughData:
    """Return the share `successes / trials` with its Wilson interval, or refuse below `minimum_trials`.

    The trials must be independent: repeats of one agent on one scenario. For trials pooled over
    scenarios use `event_rate`. The minimum can be raised, not lowered: one run gives a count.
    """

    _count(successes, "successes")
    _count(trials, "trials")
    if successes > trials:
        raise ValueError("successes must not be more than trials")
    _minimum(minimum_trials, MINIMUM_RUNS, "minimum_trials")
    _confidence(confidence)
    if trials < minimum_trials:
        return _too_few_runs(trials, minimum_trials, successes)
    lower, upper = _wilson(successes, float(trials), NormalDist().inv_cdf((1 + confidence) / 2))
    return Proportion(successes, trials, successes / trials, lower, upper, confidence)


def event_rate(
    runs: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = MINIMUM_SCENARIOS,
) -> EventRate | NotEnoughData:
    """Say how often an event happened on one side, when the trials are grouped in scenarios.

    Each value is 1.0 if the event happened in the run and 0.0 if not. A count of zero gets no
    interval around zero but an upper bound, in two forms, because how much the trials of a
    scenario resemble each other cannot be learned from a side on which nothing happened.
    Below `minimum_scenarios` there is a count and nothing else, also for a count of zero.
    """

    _confidence(confidence)
    _minimum(minimum_scenarios, MINIMUM_SCENARIOS, "minimum_scenarios")
    cells = _group(_by_key(runs, "runs"))
    values = [value for agents in cells.values() for found in agents.values() for value in found]
    if any(value not in (0, 1) for value in values):
        raise ValueError("each value must be 1.0 if the event happened and 0.0 if not")
    events = int(_fsum(values))
    trials = len(values)
    scenarios = len(cells)
    hit = sum(1 for agents in cells.values() if any(value for found in agents.values() for value in found))
    if trials < MINIMUM_RUNS:
        return _too_few_runs(trials, MINIMUM_RUNS, events)
    refusal = _uneven_or_few(cells, minimum_scenarios, f"{events} of {trials} trials. Show the count. ")
    if refusal is not None:
        return NotEnoughData(refusal.reason, refusal.detail, refusal.number_needed, refusal.available, events)
    if events in (0, trials):
        independent = -math.expm1(math.log1p(-confidence) / trials)
        alike = -math.expm1(math.log1p(-confidence) / scenarios)
        method = "exact one-sided bound for a count of zero: for independent trials, and for scenarios that end alike"
        if events == 0:
            return EventRate(0, trials, scenarios, 0, 0.0, 0.0, alike, confidence, independent, method)
        return EventRate(events, trials, scenarios, hit, 1.0, 1 - alike, 1.0, confidence, 1 - independent, method)
    rates = _scenario_means(cells)
    rate = _mean(rates)
    if max(rates) - min(rates) <= ROUNDING:
        # Scenarios that agree this well show no sign that their trials resemble each other.
        lower, upper = _wilson(rate * trials, float(trials), NormalDist().inv_cdf((1 + confidence) / 2))
        method = _OVER_TRIALS
    else:
        lower, upper = _interval_over_scenarios(rates, confidence)
        lower, upper = max(0.0, lower), min(1.0, upper)
        method = OVER_SCENARIOS
    return EventRate(events, trials, scenarios, hit, rate, lower, upper, confidence, None, method)


def summarize_repeats(values: Iterable[float], *, lower: float = 0.25, upper: float = 0.75) -> SpreadSummary | NotEnoughData:
    """Summarize repeated counts, times or costs. One value has no spread, so it is refused."""

    for name, quantile in (("lower", lower), ("upper", upper)):
        if not 0 <= _number(quantile, name) <= 1:
            raise ValueError(f"{name} must be between 0 and 1")
    if lower > upper:
        raise ValueError("lower must not be more than upper")
    ordered = sorted(_number(value, "value") for value in values)
    if len(ordered) < MINIMUM_RUNS:
        refusal = _too_few_runs(len(ordered), MINIMUM_RUNS, None)
        return NotEnoughData(refusal.reason, "Spread needs 2 repeats.", refusal.number_needed, len(ordered))
    median = _quantile(ordered, 0.5)
    low = _quantile(ordered, lower)
    high = _quantile(ordered, upper)
    width = _finite(high - low)
    if median == 0:
        relative = 0.0 if width == 0 else None
    else:
        relative = _finite(width / abs(median))
    return SpreadSummary(len(ordered), median, low, high, relative)
