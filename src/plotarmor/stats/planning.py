"""How many runs or scenarios a planned interval needs.

Every function here counts values that are independent of each other. Runs of one scenario are
not: a benchmark is planned in scenarios, and repeats only steady each scenario's own value.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from statistics import NormalDist

from ._base import MINIMUM_RUNS, _confidence, _number, _student_t_quantile, _wilson


def independent_runs_for_rate_precision(
    half_width: float, *, expected_rate: float = 0.5, confidence: float = 0.95
) -> int:
    """Return how many independent runs make the Wilson interval at most `half_width` to each side.

    The promise holds for this number and every larger one, if the observed rate is the
    expected rate to the nearest run. Runs of one scenario are not independent of each other:
    this plans the repeats of one agent on one scenario, and nothing larger.
    """

    half_width = _number(half_width, "half_width")
    if not 0 < half_width < 1:
        raise ValueError("half_width must be above 0 and below 1")
    expected = _number(expected_rate, "expected_rate")
    if not 0 <= expected <= 1:
        raise ValueError("expected_rate must be between 0 and 1")
    _confidence(confidence)
    z = NormalDist().inv_cdf((1 + confidence) / 2)

    def wide_enough(runs: int) -> bool:
        # The observed rate is a whole number of runs, so it can be up to half a run nearer to one half.
        nearer = expected + math.copysign(min(0.5 / runs, abs(0.5 - expected)), 0.5 - expected)
        lower, upper = _wilson(nearer * runs, float(runs), z)
        return (upper - lower) / 2 <= half_width

    return _smallest(wide_enough)


def independent_values_for_mean_precision(
    standard_deviation: float, half_width: float, *, confidence: float = 0.95
) -> int:
    """Return how many independent values make the t interval of their mean at most `half_width` to each side.

    The promise holds if the observed standard deviation is the one given. The values must be
    independent: for a comparison they are scenarios, and the standard deviation is the one
    between scenarios. More repeats in a scenario are not more values.
    """

    spread = _number(standard_deviation, "standard_deviation")
    if spread < 0:
        raise ValueError("standard_deviation must not be negative")
    half_width = _number(half_width, "half_width")
    if half_width <= 0:
        raise ValueError("half_width must be above 0")
    _confidence(confidence)
    probability = (1 + confidence) / 2
    return _smallest(lambda n: _student_t_quantile(probability, n - 1) * spread / math.sqrt(n) <= half_width)


def independent_runs_to_rule_out_rate(limit: float, *, confidence: float = 0.95) -> int:
    """Return how many independent runs without an event put the one-sided bound for its rate at or below `limit`.

    If runs are grouped in scenarios whose runs end alike, this is the number of scenarios.
    """

    limit = _number(limit, "limit")
    if not 0 < limit < 1:
        raise ValueError("limit must be above 0 and below 1: a rate is never above 1, so there is nothing to rule out")
    _confidence(confidence)
    runs = max(MINIMUM_RUNS, math.ceil(math.log1p(-confidence) / math.log1p(-limit)))
    # The division can land a hair to either side of a whole number.
    while runs > MINIMUM_RUNS and -math.expm1(math.log1p(-confidence) / (runs - 1)) <= limit:
        runs -= 1
    while -math.expm1(math.log1p(-confidence) / runs) > limit:
        runs += 1
    return runs


def _smallest(holds: Callable[[int], bool], ceiling: int = 10**9) -> int:
    """Return the smallest number from MINIMUM_RUNS on for which `holds`, which stays true once it is true."""

    high = MINIMUM_RUNS
    while not holds(high):
        high *= 2
        if high > ceiling:
            raise ValueError("this needs more than a thousand million runs; ask for less")
    low = max(MINIMUM_RUNS, high // 2)
    while low < high:
        middle = (low + high) // 2
        if holds(middle):
            high = middle
        else:
            low = middle + 1
    return high
