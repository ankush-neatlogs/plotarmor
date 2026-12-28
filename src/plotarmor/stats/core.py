"""Deterministic, dependency-free statistics for PlotArmor benchmarks."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from statistics import NormalDist
from typing import Iterable, Mapping, Sequence, TypeAlias


Seed: TypeAlias = int | str
PairKey: TypeAlias = tuple[str, str, Seed, int]


class RefusalReason(str, Enum):
    """Reasons that a statistic cannot be published."""

    EMPTY = "empty"
    ONE_RUN = "one_run"
    TOO_FEW_RUNS = "too_few_runs"
    TOO_FEW_CLUSTERS = "too_few_clusters"
    NO_VARIANCE = "no_variance"
    MISSING_PAIRS = "missing_pairs"
    INVALID = "invalid"


@dataclass(frozen=True, slots=True)
class NotEnoughData:
    """A refusal with no estimate field that could be read by accident."""

    reason: RefusalReason
    number_needed: int | None
    available: int | None = None
    observed: int | None = None
    detail: str = ""
    missing: tuple[PairKey, ...] = ()

    def __post_init__(self) -> None:
        if self.number_needed is not None and self.number_needed < 0:
            raise ValueError("number_needed must be non-negative or None")

    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class WilsonInterval:
    """A two-sided Wilson score interval for a proportion."""

    successes: int
    trials: int
    confidence: float
    lower: float
    upper: float

    @property
    def rate(self) -> float:
        return self.successes / self.trials


@dataclass(frozen=True, slots=True)
class RateEstimate:
    """A publishable proportion with its sample count and interval."""

    successes: int
    trials: int
    rate: float
    interval: WilsonInterval


@dataclass(frozen=True, slots=True)
class ZeroFailureBound:
    """A one-sided exact upper bound after observing zero failures."""

    runs: int
    confidence: float
    upper_bound: float

    @property
    def statement(self) -> str:
        return (
            f"0 observed failures in {self.runs} runs; the "
            f"{self.confidence:.1%} one-sided upper bound is {self.upper_bound:.3%}."
        )


@dataclass(frozen=True, slots=True)
class SpreadSummary:
    """A deterministic summary of at least two repeated numeric observations."""

    n: int
    median: float
    lower_quantile: float
    upper_quantile: float
    relative_spread: float | None


@dataclass(frozen=True, slots=True)
class ConfidenceInterval:
    """A confidence interval with the method and cluster count that produced it."""

    estimate: float
    lower: float
    upper: float
    confidence: float
    clusters: int
    method: str


@dataclass(frozen=True, slots=True)
class MetricEstimate:
    """One assessed paired metric."""

    difference: float
    interval: ConfidenceInterval
    p_value: float
    adjusted_p_value: float


@dataclass(frozen=True, slots=True)
class Measurement:
    """One baseline or candidate run in a paired comparison."""

    scenario: str
    agent: str
    seed: Seed
    repeat: int
    rate: float
    value: float

    def __post_init__(self) -> None:
        if not self.scenario or not self.agent:
            raise ValueError("scenario and agent must be non-empty")
        if isinstance(self.seed, bool) or not isinstance(self.seed, (int, str)):
            raise ValueError("seed must be an integer or string")
        if isinstance(self.repeat, bool) or not isinstance(self.repeat, int) or self.repeat < 0:
            raise ValueError("repeat must be a non-negative integer")
        rate = _finite_number(self.rate, "rate")
        if not 0 <= rate <= 1:
            raise ValueError("rate must be between 0 and 1")
        _finite_number(self.value, "value")

    @property
    def key(self) -> PairKey:
        return (self.scenario, self.agent, self.seed, self.repeat)


@dataclass(frozen=True, slots=True)
class PairedComparison:
    """A paired comparison whose primary units are scenarios."""

    clusters: int
    pairs: int
    rate: MetricEstimate | NotEnoughData
    mean: MetricEstimate | NotEnoughData
    p_value_method: str
    family: str = "all assessed metrics in this paired comparison"
    cluster_definition: str = "all agents and repeats averaged within one scenario"


@dataclass(frozen=True, slots=True)
class RatioComparison:
    """A paired candidate-to-baseline ratio with a log-scale t interval."""

    ratio: float
    interval: ConfidenceInterval
    change_interval: ConfidenceInterval
    scenarios: int
    pairs: int
    method: str


@dataclass(frozen=True, slots=True)
class VarianceChange:
    """A candidate-to-baseline variance ratio and its change interval."""

    ratio: float
    interval: ConfidenceInterval
    change_interval: ConfidenceInterval
    scenarios: int
    pairs: int
    method: str


class GateDirection(str, Enum):
    """The direction of a bound used by a benchmark gate."""

    AT_MOST = "at_most"
    AT_LEAST = "at_least"


@dataclass(frozen=True, slots=True)
class GateResult:
    """A local bound result for bench/ to combine into a report verdict."""

    verdict: str
    interval: ConfidenceInterval
    margin: float
    direction: GateDirection


def wilson_interval(successes: int, trials: int, confidence: float = 0.95) -> WilsonInterval:
    """Return a Wilson score interval for ``successes / trials``."""

    _count(successes, "successes")
    _count(trials, "trials")
    if trials == 0 or successes > trials:
        raise ValueError("successes must be between zero and trials")
    _check_confidence(confidence)
    try:
        n = float(trials)
    except (OverflowError, ValueError) as exc:
        raise ValueError("trials are too large for a finite interval") from exc
    if not math.isfinite(n):
        raise ValueError("trials are too large for a finite interval")
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    p = successes / n
    z2 = z * z
    denominator = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denominator
    half_width = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denominator
    lower = max(0.0, min(1.0, center - half_width))
    upper = max(0.0, min(1.0, center + half_width))
    _finite_number(lower, "Wilson lower bound")
    _finite_number(upper, "Wilson upper bound")
    return WilsonInterval(successes, trials, confidence, lower, upper)


def zero_failure_upper_bound(runs: int, confidence: float = 0.95) -> ZeroFailureBound:
    """Return the exact one-sided binomial upper bound after zero failures."""

    _count(runs, "runs")
    if runs == 0:
        raise ValueError("runs must be greater than zero")
    _check_confidence(confidence)
    exponent = math.log1p(-confidence) / runs
    upper = -math.expm1(exponent)
    if not math.isfinite(upper):
        raise ValueError("zero-failure bound is not finite")
    upper = max(0.0, min(1.0, upper))
    return ZeroFailureBound(runs, confidence, upper)


def assess_proportion(
    successes: int,
    trials: int,
    confidence: float = 0.95,
    *,
    minimum_trials: int = 2,
) -> RateEstimate | NotEnoughData:
    """Publish a proportion only after at least two runs are requested."""

    _count(successes, "successes")
    _count(trials, "trials")
    _check_minimum(minimum_trials, "minimum_trials")
    if trials == 0 or successes > trials:
        raise ValueError("successes must be between zero and trials")
    _check_confidence(confidence)
    if trials < minimum_trials:
        if trials == 0:
            reason = RefusalReason.EMPTY
        elif trials == 1:
            reason = RefusalReason.ONE_RUN
        else:
            reason = RefusalReason.TOO_FEW_RUNS
        return NotEnoughData(
            reason,
            minimum_trials - trials,
            available=trials,
            observed=successes,
            detail=f"Rate is not assessed until {minimum_trials} runs are present.",
        )
    interval = wilson_interval(successes, trials, confidence)
    return RateEstimate(successes, trials, successes / trials, interval)


def assess_failure_rate(
    failures: int,
    runs: int,
    confidence: float = 0.95,
    *,
    minimum_runs: int = 2,
) -> RateEstimate | NotEnoughData:
    """Publish a failure rate through the same refusal gate as any proportion."""

    return assess_proportion(failures, runs, confidence, minimum_trials=minimum_runs)


def summarize_repeats(
    values: Iterable[float],
    *,
    lower: float = 0.25,
    upper: float = 0.75,
) -> SpreadSummary | NotEnoughData:
    """Summarize repeated counts, durations, costs, or other finite numbers."""

    _check_quantile(lower, "lower")
    _check_quantile(upper, "upper")
    if lower > upper:
        raise ValueError("lower must not exceed upper")
    ordered = sorted(_finite_number(value, "value") for value in values)
    if len(ordered) < 2:
        return NotEnoughData(
            RefusalReason.EMPTY if not ordered else RefusalReason.ONE_RUN,
            2 - len(ordered),
            available=len(ordered),
            observed=len(ordered),
            detail="Spread is not assessed until two repeats are present.",
        )
    median = _quantile(ordered, 0.5)
    low = _quantile(ordered, lower)
    high = _quantile(ordered, upper)
    width = high - low
    if median == 0:
        relative = 0.0 if width == 0 else None
    else:
        relative = width / abs(median)
    return SpreadSummary(len(ordered), median, low, high, relative)


def paired_comparison(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    seed: int = 0,
    minimum_clusters: int = 3,
) -> PairedComparison | NotEnoughData:
    """Compare paired runs with scenarios as the primary clusters."""

    _check_confidence(confidence)
    _check_seed(seed)
    _check_minimum(minimum_clusters, "minimum_clusters")
    baseline_map, candidate_map, missing = _paired_maps(baseline, candidate)
    if missing:
        missing_baseline = tuple(sorted(set(candidate_map) - set(baseline_map), key=repr))
        missing_candidate = tuple(sorted(set(baseline_map) - set(candidate_map), key=repr))
        sides = []
        if missing_baseline:
            sides.append(f"{len(missing_baseline)} candidate pair(s) lack baseline runs")
        if missing_candidate:
            sides.append(f"{len(missing_candidate)} baseline pair(s) lack candidate runs")
        return NotEnoughData(
            RefusalReason.MISSING_PAIRS,
            len(missing),
            available=min(len(baseline_map), len(candidate_map)),
            detail="; ".join(sides),
            missing=missing,
        )

    grouped = _group_pairs_by_scenario(baseline_map, candidate_map)
    if len(grouped) < minimum_clusters:
        return NotEnoughData(
            RefusalReason.TOO_FEW_CLUSTERS,
            minimum_clusters - len(grouped),
            available=len(grouped),
            detail=f"At least {minimum_clusters} scenarios are required.",
        )

    rate_differences: list[float] = []
    mean_differences: list[float] = []
    for baseline_items, candidate_items in grouped.values():
        rate_differences.append(_mean(item.rate for item in candidate_items) - _mean(item.rate for item in baseline_items))
        mean_differences.append(_mean(item.value for item in candidate_items) - _mean(item.value for item in baseline_items))

    rate = _metric_estimate(rate_differences, confidence)
    mean = _metric_estimate(mean_differences, confidence)
    p_values: dict[str, float] = {}
    if isinstance(rate, MetricEstimate):
        p_values["rate"] = _paired_sign_flip_p_value(tuple(rate_differences), seed)
    if isinstance(mean, MetricEstimate):
        p_values["mean"] = _paired_sign_flip_p_value(tuple(mean_differences), seed + 1)
    adjusted = holm_adjust_named(p_values)
    rate = _with_adjusted_p(rate, adjusted.get("rate"))
    mean = _with_adjusted_p(mean, adjusted.get("mean"))
    return PairedComparison(
        clusters=len(grouped),
        pairs=len(baseline_map),
        rate=rate,
        mean=mean,
        p_value_method=(
            "exact paired sign-flip over scenario differences through 16 scenarios; "
            "deterministic Monte Carlo above 16"
        ),
    )


def paired_comparison_by_agent(
    baseline: Iterable[Measurement], candidate: Iterable[Measurement], **kwargs: object
) -> dict[str, PairedComparison | NotEnoughData]:
    """Return a separately labelled diagnostic comparison for each agent."""

    baseline_items = tuple(baseline)
    candidate_items = tuple(candidate)
    agents = sorted({item.agent for item in (*baseline_items, *candidate_items)})
    return {
        agent: paired_comparison(
            (item for item in baseline_items if item.agent == agent),
            (item for item in candidate_items if item.agent == agent),
            **kwargs,
        )
        for agent in agents
    }


def paired_ratio(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = 3,
) -> RatioComparison | NotEnoughData:
    """Compare positive values as candidate-to-baseline ratios by scenario."""

    _check_confidence(confidence)
    _check_minimum(minimum_scenarios, "minimum_scenarios")
    baseline_map, candidate_map, missing = _paired_maps(baseline, candidate)
    if missing:
        return NotEnoughData(
            RefusalReason.MISSING_PAIRS,
            len(missing),
            available=min(len(baseline_map), len(candidate_map)),
            detail="Baseline and candidate pair keys differ.",
            missing=missing,
        )
    grouped = _group_pairs_by_scenario(baseline_map, candidate_map)
    if len(grouped) < minimum_scenarios:
        return NotEnoughData(
            RefusalReason.TOO_FEW_CLUSTERS,
            minimum_scenarios - len(grouped),
            available=len(grouped),
            detail=f"At least {minimum_scenarios} scenarios are required.",
        )
    log_ratios: list[float] = []
    for baseline_items, candidate_items in grouped.values():
        baseline_mean = _mean(item.value for item in baseline_items)
        candidate_mean = _mean(item.value for item in candidate_items)
        if baseline_mean <= 0 or candidate_mean <= 0:
            return NotEnoughData(
                RefusalReason.INVALID,
                None,
                available=len(grouped),
                detail="Ratio intervals require positive baseline and candidate means.",
            )
        log_ratios.append(math.log(candidate_mean / baseline_mean))
    log_interval = _t_interval(log_ratios, confidence, minimum_scenarios)
    if isinstance(log_interval, NotEnoughData):
        return log_interval
    ratio = math.exp(log_interval.estimate)
    lower = math.exp(log_interval.lower)
    upper = math.exp(log_interval.upper)
    interval = ConfidenceInterval(ratio, lower, upper, confidence, len(grouped), log_interval.method)
    change = ConfidenceInterval(ratio - 1, lower - 1, upper - 1, confidence, len(grouped), log_interval.method)
    return RatioComparison(ratio, interval, change, len(grouped), len(baseline_map), interval.method)


def variance_change(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    minimum_scenarios: int = 3,
) -> VarianceChange | NotEnoughData:
    """Compare candidate-to-baseline repeat variance ratios by scenario."""

    _check_confidence(confidence)
    _check_minimum(minimum_scenarios, "minimum_scenarios")
    baseline_map, candidate_map, missing = _paired_maps(baseline, candidate)
    if missing:
        return NotEnoughData(
            RefusalReason.MISSING_PAIRS,
            len(missing),
            available=min(len(baseline_map), len(candidate_map)),
            detail="Baseline and candidate pair keys differ.",
            missing=missing,
        )
    grouped = _group_pairs_by_scenario(baseline_map, candidate_map)
    if len(grouped) < minimum_scenarios:
        return NotEnoughData(
            RefusalReason.TOO_FEW_CLUSTERS,
            minimum_scenarios - len(grouped),
            available=len(grouped),
            detail=f"At least {minimum_scenarios} scenarios are required.",
        )
    log_ratios: list[float] = []
    for baseline_items, candidate_items in grouped.values():
        baseline_repeats = _repeat_means(baseline_items)
        candidate_repeats = _repeat_means(candidate_items)
        if len(baseline_repeats) < 2 or len(candidate_repeats) < 2:
            return NotEnoughData(
                RefusalReason.TOO_FEW_RUNS,
                None,
                available=min(len(baseline_repeats), len(candidate_repeats)),
                detail="Each scenario needs at least two repeats for a variance.",
            )
        baseline_variance = _sample_variance(baseline_repeats)
        candidate_variance = _sample_variance(candidate_repeats)
        if baseline_variance <= 0 or candidate_variance <= 0:
            return NotEnoughData(
                RefusalReason.NO_VARIANCE,
                None,
                available=len(grouped),
                detail="Each scenario needs positive baseline and candidate variance.",
            )
        log_ratios.append(math.log(candidate_variance / baseline_variance))
    log_interval = _t_interval(log_ratios, confidence, minimum_scenarios)
    if isinstance(log_interval, NotEnoughData):
        return log_interval
    ratio = math.exp(log_interval.estimate)
    lower = math.exp(log_interval.lower)
    upper = math.exp(log_interval.upper)
    method = "t interval on log candidate-to-baseline sample-variance ratios by scenario"
    interval = ConfidenceInterval(ratio, lower, upper, confidence, len(grouped), method)
    change = ConfidenceInterval(ratio - 1, lower - 1, upper - 1, confidence, len(grouped), method)
    return VarianceChange(ratio, interval, change, len(grouped), len(baseline_map), method)


def evaluate_gate(
    interval: ConfidenceInterval,
    margin: float,
    direction: GateDirection | str,
) -> GateResult:
    """Evaluate one interval bound; bench/ combines the returned local result."""

    if not isinstance(interval, ConfidenceInterval):
        raise TypeError("interval must be a ConfidenceInterval")
    margin = _finite_number(margin, "margin")
    direction = _gate_direction(direction)
    if direction is GateDirection.AT_MOST:
        if interval.upper <= margin:
            verdict = "met"
        elif interval.lower > margin:
            verdict = "not met"
        else:
            verdict = "cannot tell"
    else:
        if interval.lower >= margin:
            verdict = "met"
        elif interval.upper < margin:
            verdict = "not met"
        else:
            verdict = "cannot tell"
    return GateResult(verdict, interval, margin, direction)


def holm_adjust(p_values: Sequence[float]) -> tuple[float, ...]:
    """Return Holm step-down adjusted p-values in the original order."""

    values = tuple(_probability(value, "p_value") for value in p_values)
    order = sorted(range(len(values)), key=lambda index: (values[index], index))
    adjusted = [0.0] * len(values)
    running = 0.0
    total = len(values)
    for rank, index in enumerate(order):
        running = max(running, (total - rank) * values[index])
        adjusted[index] = min(1.0, running)
    return tuple(adjusted)


def holm_adjust_named(p_values: Mapping[str, float]) -> dict[str, float]:
    """Return Holm adjusted p-values keyed by the supplied metric names."""

    names = tuple(p_values)
    adjusted = holm_adjust(tuple(p_values[name] for name in names))
    return dict(zip(names, adjusted, strict=True))


def repeats_for_proportion_precision(
    precision: float,
    confidence: float = 0.95,
    *,
    expected_rate: float = 0.5,
) -> int:
    """Search for repeats whose Wilson half-width meets the requested precision."""

    precision = _positive_number(precision, "precision")
    _check_confidence(confidence)
    expected_rate = _probability(expected_rate, "expected_rate")
    for trials in range(2, 10_000_001):
        successes = min(trials, max(0, math.floor(expected_rate * trials + 0.5)))
        interval = wilson_interval(successes, trials, confidence)
        if (interval.upper - interval.lower) / 2 <= precision:
            return trials
    raise ValueError("no proportion sample size meets the requested precision")


def repeats_for_mean_precision(
    standard_deviation: float,
    precision: float,
    confidence: float = 0.95,
) -> int:
    """Search for repeats whose Student-t mean half-width meets the precision."""

    standard_deviation = _nonnegative_number(standard_deviation, "standard_deviation")
    precision = _positive_number(precision, "precision")
    _check_confidence(confidence)
    for repeats in range(2, 10_001):
        critical = _student_t_quantile((1 + confidence) / 2, repeats - 1)
        if critical * standard_deviation / math.sqrt(repeats) <= precision:
            return repeats
    raise ValueError("no mean sample size meets the requested precision")


def repeats_for_precision(
    precision: float,
    confidence: float = 0.95,
    *,
    expected_rate: float = 0.5,
    standard_deviation: float | None = None,
) -> int:
    """Return repeats for a proportion or mean under an independent-run model."""

    if standard_deviation is None:
        return repeats_for_proportion_precision(precision, confidence, expected_rate=expected_rate)
    return repeats_for_mean_precision(standard_deviation, precision, confidence)


def repeats_to_rule_out_failure_rate(limit: float, confidence: float = 0.95) -> int:
    """Return repeats so zero failures has an exact upper bound at or below ``limit``."""

    limit = _probability(limit, "limit")
    if limit == 0 or limit == 1:
        raise ValueError("limit must be strictly between zero and one")
    _check_confidence(confidence)
    return max(2, math.ceil(math.log1p(-confidence) / math.log1p(-limit)))


wilson = wilson_interval
spread = summarize_repeats
required_repeats = repeats_for_precision


def _paired_maps(
    baseline: Iterable[Measurement], candidate: Iterable[Measurement]
) -> tuple[dict[PairKey, Measurement], dict[PairKey, Measurement], tuple[PairKey, ...]]:
    baseline_map = _measurement_map(baseline, "baseline")
    candidate_map = _measurement_map(candidate, "candidate")
    missing = tuple(sorted(set(baseline_map) ^ set(candidate_map), key=repr))
    return baseline_map, candidate_map, missing


def _measurement_map(values: Iterable[Measurement], name: str) -> dict[PairKey, Measurement]:
    result: dict[PairKey, Measurement] = {}
    for item in values:
        if not isinstance(item, Measurement):
            raise TypeError(f"{name} values must contain Measurement instances")
        if item.key in result:
            raise ValueError(f"duplicate {name} measurement key {item.key!r}")
        result[item.key] = item
    if not result:
        raise ValueError(f"{name} must contain at least one measurement")
    return result


def _group_pairs_by_scenario(
    baseline: Mapping[PairKey, Measurement], candidate: Mapping[PairKey, Measurement]
) -> dict[str, tuple[list[Measurement], list[Measurement]]]:
    grouped: dict[str, tuple[list[Measurement], list[Measurement]]] = {}
    for key in sorted(baseline, key=repr):
        baseline_item = baseline[key]
        candidate_item = candidate[key]
        grouped.setdefault(baseline_item.scenario, ([], []))[0].append(baseline_item)
        grouped[baseline_item.scenario][1].append(candidate_item)
    return grouped


def _repeat_means(items: Sequence[Measurement]) -> list[float]:
    grouped: dict[tuple[Seed, int], list[float]] = {}
    for item in items:
        grouped.setdefault((item.seed, item.repeat), []).append(item.value)
    return [_mean(values) for _, values in sorted(grouped.items(), key=repr)]


def _metric_estimate(values: Sequence[float], confidence: float) -> MetricEstimate | NotEnoughData:
    interval = _t_interval(values, confidence, len(values))
    if isinstance(interval, NotEnoughData):
        return interval
    p_value = _paired_sign_flip_p_value(tuple(values), 0)
    return MetricEstimate(interval.estimate, interval, p_value, p_value)


def _with_adjusted_p(
    result: MetricEstimate | NotEnoughData, adjusted: float | None
) -> MetricEstimate | NotEnoughData:
    if isinstance(result, NotEnoughData) or adjusted is None:
        return result
    return MetricEstimate(result.difference, result.interval, result.p_value, adjusted)


def _t_interval(
    values: Sequence[float], confidence: float, minimum_clusters: int
) -> ConfidenceInterval | NotEnoughData:
    count = len(values)
    if count < minimum_clusters:
        return NotEnoughData(
            RefusalReason.TOO_FEW_CLUSTERS,
            minimum_clusters - count,
            available=count,
            detail=f"At least {minimum_clusters} clusters are required.",
        )
    estimate = _mean(values)
    variance = _sample_variance(values)
    if variance == 0:
        return NotEnoughData(
            RefusalReason.NO_VARIANCE,
            None,
            available=count,
            detail="The clusters have no variance information.",
        )
    critical = _student_t_quantile((1 + confidence) / 2, count - 1)
    half_width = critical * math.sqrt(variance / count)
    lower = estimate - half_width
    upper = estimate + half_width
    _finite_number(lower, "interval lower bound")
    _finite_number(upper, "interval upper bound")
    return ConfidenceInterval(
        estimate,
        lower,
        upper,
        confidence,
        count,
        "Student-t interval on scenario cluster means",
    )


def _paired_sign_flip_p_value(differences: tuple[float, ...], seed: int) -> float:
    count = len(differences)
    observed = abs(_mean(differences))
    scale = max(1.0, observed, *(abs(value) for value in differences))
    tolerance = 1e-12 * scale
    if count <= 16:
        extreme = 0
        total = 1 << count
        for mask in range(total):
            signed = _mean(
                difference if mask & (1 << index) else -difference
                for index, difference in enumerate(differences)
            )
            if abs(signed) + tolerance >= observed:
                extreme += 1
        return extreme / total
    stream = _SeedStream(seed)
    simulations = 4_000
    extreme = 0
    for _ in range(simulations):
        signed = _mean(
            difference if stream.next_u64() & 1 else -difference for difference in differences
        )
        if abs(signed) + tolerance >= observed:
            extreme += 1
    return (extreme + 1) / (simulations + 1)


def _sample_variance(values: Sequence[float]) -> float:
    if len(values) < 2:
        raise ValueError("at least two values are required")
    mean = _mean(values)
    return math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1)


def _mean(values: Iterable[float]) -> float:
    values = tuple(values)
    if not values:
        raise ValueError("at least one value is required")
    return math.fsum(values) / len(values)


def _quantile(ordered: Sequence[float], probability: float) -> float:
    if not ordered:
        raise ValueError("at least one value is required")
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _student_t_quantile(probability: float, degrees_of_freedom: int) -> float:
    if not 0.5 < probability < 1:
        raise ValueError("probability must be between 0.5 and 1")
    if degrees_of_freedom < 1:
        raise ValueError("degrees_of_freedom must be positive")
    low = 0.0
    high = 1.0
    while _student_t_cdf(high, degrees_of_freedom) < probability:
        high *= 2
        if high > 1e16:
            raise ValueError("Student-t quantile is not finite")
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
    qab = a + b
    qap = a + 1
    qam = a - 1
    c = 1.0
    denominator = 1 - qab * x / qap
    if abs(denominator) < 1e-300:
        denominator = 1e-300
    denominator = 1 / denominator
    result = denominator
    for index in range(1, 201):
        even = 2 * index
        coefficient = index * (b - index) * x / ((qam + even) * (a + even))
        denominator = 1 + coefficient * denominator
        if abs(denominator) < 1e-300:
            denominator = 1e-300
        c = 1 + coefficient / c
        if abs(c) < 1e-300:
            c = 1e-300
        denominator = 1 / denominator
        result *= c * denominator
        coefficient = -(a + index) * (qab + index) * x / ((a + even) * (qap + even))
        denominator = 1 + coefficient * denominator
        if abs(denominator) < 1e-300:
            denominator = 1e-300
        c = 1 + coefficient / c
        if abs(c) < 1e-300:
            c = 1e-300
        denominator = 1 / denominator
        delta = c * denominator
        result *= delta
        if abs(delta - 1) < 3e-14:
            return result
    raise ValueError("Student-t beta calculation did not converge")


class _SeedStream:
    def __init__(self, seed: int) -> None:
        _check_seed(seed)
        self.state = seed & ((1 << 64) - 1)

    def next_u64(self) -> int:
        self.state = (self.state + 0x9E3779B97F4A7C15) & ((1 << 64) - 1)
        value = self.state
        value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & ((1 << 64) - 1)
        value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & ((1 << 64) - 1)
        return value ^ (value >> 31)


def _finite_number(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        value = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


def _nonnegative_number(value: float, name: str) -> float:
    value = _finite_number(value, name)
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _positive_number(value: float, name: str) -> float:
    value = _finite_number(value, name)
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


def _probability(value: float, name: str) -> float:
    value = _finite_number(value, name)
    if not 0 <= value <= 1:
        raise ValueError(f"{name} must be between zero and one")
    return value


def _check_confidence(confidence: float) -> None:
    confidence = _finite_number(confidence, "confidence")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between zero and one")


def _check_quantile(value: float, name: str) -> None:
    value = _finite_number(value, name)
    if not 0 <= value <= 1:
        raise ValueError(f"{name} must be between zero and one")


def _check_minimum(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 2:
        raise ValueError(f"{name} must be at least two")


def _check_seed(seed: int) -> None:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")


def _count(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _gate_direction(direction: GateDirection | str) -> GateDirection:
    if isinstance(direction, GateDirection):
        return direction
    try:
        return GateDirection(direction)
    except ValueError as exc:
        raise ValueError("direction must be 'at_most' or 'at_least'") from exc


__all__ = [
    "ConfidenceInterval",
    "GateDirection",
    "GateResult",
    "Measurement",
    "MetricEstimate",
    "NotEnoughData",
    "PairedComparison",
    "RateEstimate",
    "RatioComparison",
    "RefusalReason",
    "Seed",
    "SpreadSummary",
    "VarianceChange",
    "WilsonInterval",
    "ZeroFailureBound",
    "assess_failure_rate",
    "assess_proportion",
    "evaluate_gate",
    "holm_adjust",
    "holm_adjust_named",
    "paired_comparison",
    "paired_comparison_by_agent",
    "paired_ratio",
    "repeats_for_mean_precision",
    "repeats_for_precision",
    "repeats_for_proportion_precision",
    "repeats_to_rule_out_failure_rate",
    "required_repeats",
    "spread",
    "summarize_repeats",
    "variance_change",
    "wilson",
    "wilson_interval",
    "zero_failure_upper_bound",
]
