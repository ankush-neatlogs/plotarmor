"""What every part of the statistics shares: the refusal, the measurement, and exact arithmetic.

Sums are made with math.fsum, which is exact. A result then does not depend on the order of
the runs or on the version of Python, and a result that is too large to be a number is an error.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TypeAlias

MINIMUM_RUNS = 2
# Below six scenarios a t interval over 0-or-1 outcomes was not checked, and is too wide to decide anything.
MINIMUM_SCENARIOS = 6

# Scenario values that differ by less than this share of their size differ only by rounding.
ROUNDING = 1e-12

PairKey: TypeAlias = tuple[str, str, int | str]
# Scenario, then agent, then the values of its repeats.
Cells: TypeAlias = dict[str, dict[str, list[float]]]

OVER_SCENARIOS = "Student t interval over one value for each scenario, lengthened on the side of its skewness"


class RefusalReason(str, Enum):
    """Why a number is not given."""

    NO_RUNS = "no_runs"
    ONE_RUN = "one_run"
    TOO_FEW_RUNS = "too_few_runs"
    TOO_FEW_SCENARIOS = "too_few_scenarios"
    NO_SPREAD = "no_spread"
    MISSING_PAIRS = "missing_pairs"
    UNEVEN_AGENTS = "uneven_agents"
    NOT_POSITIVE = "not_positive"
    UNKNOWN_VALUES = "unknown_values"


@dataclass(frozen=True, slots=True)
class NotEnoughData:
    """A refusal. It has no estimate, so none can be read from it by accident, and it is false.

    `number_needed` is how many more runs, pairs or scenarios would lift the refusal. It is None
    when more of the same would not help. `observed` is a count that may still be shown.
    """

    reason: RefusalReason
    detail: str
    number_needed: int | None = None
    available: int | None = None
    observed: int | None = None
    missing: tuple[PairKey, ...] = ()

    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class Measurement:
    """One number from one run: 1.0 or 0.0 for an outcome, or a cost, a time, a count.

    `repeat` tells the runs of one agent on one scenario apart. If the benchmark uses several
    seeds for a scenario, put the seed in it: "7:0".
    """

    scenario: str
    agent: str
    repeat: int | str
    value: float

    def __post_init__(self) -> None:
        for name in ("scenario", "agent"):
            text = getattr(self, name)
            if not isinstance(text, str) or not text:
                raise ValueError(f"{name} must be a non-empty string")
        repeat = self.repeat
        if isinstance(repeat, bool) or not isinstance(repeat, (int, str)) or repeat == "":
            raise ValueError("repeat must be an integer or a non-empty string")
        _number(self.value, "value")

    @property
    def key(self) -> PairKey:
        return (self.scenario, self.agent, self.repeat)


def _by_key(runs: Iterable[Measurement], side: str) -> dict[PairKey, float]:
    found: dict[PairKey, float] = {}
    for run in runs:
        if not isinstance(run, Measurement):
            raise TypeError(f"{side} must hold Measurement values")
        if run.key in found:
            raise ValueError(f"{side} has two runs with scenario, agent and repeat {run.key!r}; number the repeats")
        found[run.key] = float(run.value)
    return found


def _group(found: Mapping[PairKey, float]) -> Cells:
    cells: Cells = {}
    for scenario, agent, repeat in sorted(found, key=repr):
        cells.setdefault(scenario, {}).setdefault(agent, []).append(found[(scenario, agent, repeat)])
    return dict(sorted(cells.items()))


def _uneven_or_few(cells: Cells, minimum_scenarios: int, seen: str) -> NotEnoughData | None:
    if len({frozenset(agents) for agents in cells.values()}) > 1:
        return NotEnoughData(
            RefusalReason.UNEVEN_AGENTS,
            f"{seen}Not every scenario was run by the same agents, so the scenarios cannot be compared with each "
            "other. Run every agent on every scenario, or look at the agents one at a time.",
            available=len(cells),
        )
    if len(cells) < minimum_scenarios:
        return NotEnoughData(
            RefusalReason.TOO_FEW_SCENARIOS,
            f"{seen}An interval needs {minimum_scenarios} scenarios, and there are {len(cells)}. More repeats do "
            "not help.",
            number_needed=minimum_scenarios - len(cells),
            available=len(cells),
        )
    return None


def _scenario_means(cells: Cells) -> list[float]:
    """Average the repeats of each agent, then the agents of each scenario, so that each agent counts the same."""

    return [_mean([_mean(found) for found in agents.values()]) for agents in cells.values()]


def _interval_over_scenarios(values: Sequence[float], confidence: float) -> tuple[float, float]:
    """Return a t interval for the mean of the scenarios' values, lengthened on the side of their skewness.

    A few scenarios often carry most of a difference: harm that happens in three scenarios of
    eighteen. A plain t interval is then too short on the side of those scenarios, and misses
    the truth far more often than it says. The transformation of Hall, "On the removal of
    skewness by transformation", Journal of the Royal Statistical Society B 54(1), 1992, moves
    both ends to that side. Skewness measured on few scenarios is itself uncertain, so only the
    end that moves outward is used: the interval is never shorter than the plain one on either
    side. docs/statistics.md has the coverage of all three. The values must differ.
    """

    count = len(values)
    centre = _mean(values)
    # Distances are taken as shares of the largest, so that very small and very large values keep their spread.
    largest = max(abs(value - centre) for value in values)
    shares = [(value - centre) / largest for value in values]
    deviation = math.sqrt(_fsum(share * share for share in shares) / (count - 1))
    spread = largest * deviation
    skewness = count / ((count - 1) * (count - 2)) * _fsum((share / deviation) ** 3 for share in shares)
    reach = _student_t_quantile((1 + confidence) / 2, count - 1) / math.sqrt(count)

    def back(point: float) -> float:
        # The inverse of Hall's transformation. Below this skewness it is the point itself to seven digits.
        if abs(skewness) < 1e-6:
            return point
        return 3 * (math.cbrt(1 + skewness * (point - skewness / (6 * count))) - 1) / skewness

    lower = centre - spread * max(reach, back(reach))
    upper = centre + spread * max(reach, -back(-reach))
    return _finite(lower), _finite(upper)


def _wilson(successes: float, trials: float, z: float) -> tuple[float, float]:
    """Return the Wilson score limits. Brown, Cai and DasGupta, Statistical Science 16(2), 2001, equation 5."""

    rate = successes / trials
    centre = (rate + z * z / (2 * trials)) / (1 + z * z / trials)
    half_width = z * math.sqrt(rate * (1 - rate) / trials + z * z / (4 * trials * trials)) / (1 + z * z / trials)
    # At no successes the lower limit is zero by the formula, and rounding must not move it.
    lower = 0.0 if successes == 0 else max(0.0, _finite(centre - half_width))
    upper = 1.0 if successes == trials else min(1.0, _finite(centre + half_width))
    return lower, upper


def _too_few_runs(trials: int, minimum: int, observed: int | None) -> NotEnoughData:
    if trials == 0:
        reason, detail = RefusalReason.NO_RUNS, "There are no runs."
    elif trials == 1:
        reason, detail = RefusalReason.ONE_RUN, "One run gives a count, not a rate. The rate is not assessed."
    else:
        reason = RefusalReason.TOO_FEW_RUNS
        detail = f"{trials} runs are fewer than the {minimum} that a rate needs here. Show the count."
    return NotEnoughData(reason, detail, number_needed=minimum - trials, available=trials, observed=observed)


def _fsum(values: Iterable[float]) -> float:
    # math.fsum is exact, so a sum does not depend on the order of the runs or on the version of Python.
    try:
        return _finite(math.fsum(values))
    except OverflowError:
        return _finite(math.inf)


def _mean(values: Sequence[float]) -> float:
    return _fsum(values) / len(values)


def _variance(values: Sequence[float]) -> float:
    centre = _mean(values)
    return _fsum((value - centre) * (value - centre) for value in values) / (len(values) - 1)


def _quantile(ordered: Sequence[float], probability: float) -> float:
    position = (len(ordered) - 1) * probability
    below = math.floor(position)
    above = math.ceil(position)
    return _finite(ordered[below] + (ordered[above] - ordered[below]) * (position - below))


def _finite(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("the values are too large for a finite result; give them in a larger unit")
    return value


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _count(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number, zero or more")
    _number(value, name)


def _minimum(value: object, floor: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < floor:
        raise ValueError(f"{name} must be a whole number, {floor} or more; it can be raised, not lowered")


def _confidence(confidence: object) -> None:
    if not 0.5 <= _number(confidence, "confidence") < 1:
        raise ValueError("confidence must be at least 0.5 and below 1, such as 0.95")


def _percent(share: float) -> str:
    return f"{share:.1%}" if share >= 0.001 or share == 0 else f"{share:.3%}"


def _student_t_quantile(probability: float, degrees_of_freedom: int) -> float:
    low = 0.0
    high = 1.0
    while _student_t_cdf(high, degrees_of_freedom) < probability:
        high *= 2
        if high > 1e16:
            raise ValueError("confidence is too close to 1 for a finite interval")
    for _ in range(80):
        middle = (low + high) / 2
        if _student_t_cdf(middle, degrees_of_freedom) < probability:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _student_t_cdf(value: float, degrees_of_freedom: int) -> float:
    if value == 0:
        return 0.5
    x = degrees_of_freedom / (degrees_of_freedom + value * value)
    beta = _regularized_beta(x, degrees_of_freedom / 2, 0.5)
    return 1 - beta / 2 if value > 0 else beta / 2


def _regularized_beta(x: float, a: float, b: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    log_term = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    log_term += a * math.log(x) + b * math.log1p(-x)
    factor = math.exp(log_term)
    if x < (a + 1) / (a + b + 2):
        return factor * _beta_fraction(a, b, x) / a
    return 1 - factor * _beta_fraction(b, a, 1 - x) / b


def _beta_fraction(a: float, b: float, x: float) -> float:
    """Return the continued fraction of the incomplete beta function, by Lentz's method."""

    tiny = 1e-300
    c = 1.0
    d = 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    result = d
    for index in range(1, 1001):
        even = 2 * index
        for coefficient in (
            index * (b - index) * x / ((a - 1 + even) * (a + even)),
            -(a + index) * (a + b + index) * x / ((a + even) * (a + 1 + even)),
        ):
            d = 1 + coefficient * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + coefficient / c
            c = c if abs(c) > tiny else tiny
            result *= c * d
        if abs(c * d - 1) < 3e-14:
            return result
    raise ValueError("the t distribution did not settle; this many scenarios are not supported")
