"""Deterministic, dependency-free statistics for PlotArmor benchmarks."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from statistics import NormalDist
from typing import Iterable, Mapping, Sequence, TypeAlias


Seed: TypeAlias = int | str
PairKey: TypeAlias = tuple[str, str, Seed, int]
ClusterKey: TypeAlias = tuple[str, str]


class RefusalReason(str, Enum):
    """Reasons that a statistic cannot be published."""

    EMPTY = "empty"
    ONE_RUN = "one_run"
    TOO_FEW_CLUSTERS = "too_few_clusters"
    NO_VARIANCE = "no_variance"
    MISSING_PAIRS = "missing_pairs"


@dataclass(frozen=True, slots=True)
class NotEnoughData:
    """A refusal that has no rate, mean, or other estimate to read by accident."""

    reason: RefusalReason
    number_needed: int
    available: int | None = None
    observed: int | None = None
    detail: str = ""
    missing: tuple[PairKey, ...] = ()

    def __post_init__(self) -> None:
        if self.number_needed < 0:
            raise ValueError("number_needed must be non-negative")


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
    """A deterministic summary of repeated numeric observations."""

    n: int
    median: float
    lower_quantile: float
    upper_quantile: float
    relative_spread: float | None


@dataclass(frozen=True, slots=True)
class ClusterValue:
    """One numeric observation identified by its scenario and agent cluster."""

    scenario: str
    agent: str
    value: float

    def __post_init__(self) -> None:
        _finite_number(self.value, "value")


@dataclass(frozen=True, slots=True)
class BootstrapInterval:
    """A percentile cluster-bootstrap interval with its reproducibility inputs."""

    estimate: float
    lower: float
    upper: float
    confidence: float
    replicates: int
    seed: int
    clusters: int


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

    @property
    def cluster(self) -> ClusterKey:
        return (self.scenario, self.agent)


@dataclass(frozen=True, slots=True)
class PairedComparison:
    """A paired comparison whose units are scenario-agent clusters."""

    clusters: int
    pairs: int
    rate_difference: float
    mean_difference: float
    rate_interval: BootstrapInterval
    mean_interval: BootstrapInterval
    rate_p_value: float
    mean_p_value: float
    rate_adjusted_p_value: float
    mean_adjusted_p_value: float
    bootstrap_seed: int
    p_value_method: str
    family: str = "rate and mean metrics in this paired comparison"
    cluster_definition: str = "all repeats for one scenario-agent pair"


class _SeedStream:
    """A small integer generator whose sequence does not depend on Python internals."""

    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer")
        self.state = seed & ((1 << 64) - 1)

    def next_u64(self) -> int:
        self.state = (self.state + 0x9E3779B97F4A7C15) & ((1 << 64) - 1)
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & ((1 << 64) - 1)
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & ((1 << 64) - 1)
        return z ^ (z >> 31)

    def index(self, size: int) -> int:
        return self.next_u64() % size


def wilson_interval(successes: int, trials: int, confidence: float = 0.95) -> WilsonInterval:
    """Return a Wilson score interval for ``successes / trials``."""

    _count(successes, "successes")
    _count(trials, "trials")
    if trials == 0 or successes > trials:
        raise ValueError("successes must be between zero and trials")
    _check_confidence(confidence)
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    n = float(trials)
    p = successes / n
    z2 = z * z
    denominator = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denominator
    half_width = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denominator
    return WilsonInterval(successes, trials, confidence, center - half_width, center + half_width)


def zero_failure_upper_bound(runs: int, confidence: float = 0.95) -> ZeroFailureBound:
    """Return the exact one-sided binomial upper bound after zero failures."""

    _count(runs, "runs")
    if runs == 0:
        raise ValueError("runs must be greater than zero")
    _check_confidence(confidence)
    upper = 1 - (1 - confidence) ** (1 / runs)
    return ZeroFailureBound(runs, confidence, upper)


def assess_proportion(
    successes: int,
    trials: int,
    confidence: float = 0.95,
    *,
    minimum_trials: int = 2,
) -> RateEstimate | NotEnoughData:
    """Publish a proportion only after the minimum repeat count is present."""

    _count(successes, "successes")
    _count(trials, "trials")
    _count(minimum_trials, "minimum_trials")
    if trials == 0 or successes > trials:
        raise ValueError("successes must be between zero and trials")
    _check_confidence(confidence)
    if trials < minimum_trials:
        return NotEnoughData(
            RefusalReason.ONE_RUN if trials == 1 else RefusalReason.EMPTY,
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
) -> SpreadSummary:
    """Summarize repeated counts, durations, costs, or other finite numbers."""

    _check_quantile(lower, "lower")
    _check_quantile(upper, "upper")
    if lower > upper:
        raise ValueError("lower must not exceed upper")
    ordered = sorted(_finite_number(value, "value") for value in values)
    if not ordered:
        raise ValueError("at least one value is required")
    median = _quantile(ordered, 0.5)
    low = _quantile(ordered, lower)
    high = _quantile(ordered, upper)
    width = high - low
    if median == 0:
        relative = 0.0 if width == 0 else None
    else:
        relative = width / abs(median)
    return SpreadSummary(len(ordered), median, low, high, relative)


def cluster_bootstrap(
    values: Iterable[ClusterValue],
    *,
    confidence: float = 0.95,
    replicates: int = 2_000,
    seed: int = 0,
) -> BootstrapInterval | NotEnoughData:
    """Bootstrap scenario-agent clusters while keeping all repeats in each cluster."""

    _check_confidence(confidence)
    _check_replicates(replicates)
    _check_seed(seed)
    grouped: dict[ClusterKey, list[float]] = {}
    for item in values:
        if not isinstance(item, ClusterValue):
            raise TypeError("values must contain ClusterValue instances")
        grouped.setdefault((item.scenario, item.agent), []).append(item.value)
    cluster_values = tuple(sum(items) / len(items) for items in grouped.values())
    return _bootstrap_cluster_means(cluster_values, confidence, replicates, seed)


def paired_comparison(
    baseline: Iterable[Measurement],
    candidate: Iterable[Measurement],
    *,
    confidence: float = 0.95,
    replicates: int = 2_000,
    seed: int = 0,
    minimum_clusters: int = 2,
) -> PairedComparison | NotEnoughData:
    """Compare paired runs and resample complete scenario-agent clusters."""

    _check_confidence(confidence)
    _check_replicates(replicates)
    _check_seed(seed)
    _count(minimum_clusters, "minimum_clusters")
    baseline_map = _measurement_map(baseline, "baseline")
    candidate_map = _measurement_map(candidate, "candidate")
    baseline_keys = set(baseline_map)
    candidate_keys = set(candidate_map)
    missing_baseline = tuple(sorted(candidate_keys - baseline_keys, key=repr))
    missing_candidate = tuple(sorted(baseline_keys - candidate_keys, key=repr))
    missing = tuple(sorted(set(missing_baseline) | set(missing_candidate), key=repr))
    if missing:
        sides = []
        if missing_baseline:
            sides.append(f"{len(missing_baseline)} candidate pair(s) lack baseline runs")
        if missing_candidate:
            sides.append(f"{len(missing_candidate)} baseline pair(s) lack candidate runs")
        return NotEnoughData(
            RefusalReason.MISSING_PAIRS,
            len(missing),
            available=min(len(baseline_keys), len(candidate_keys)),
            detail="; ".join(sides),
            missing=missing,
        )

    grouped: dict[ClusterKey, tuple[list[Measurement], list[Measurement]]] = {}
    for key in sorted(baseline_map, key=repr):
        baseline_item = baseline_map[key]
        candidate_item = candidate_map[key]
        grouped.setdefault(baseline_item.cluster, ([], []))[0].append(baseline_item)
        grouped[baseline_item.cluster][1].append(candidate_item)
    if len(grouped) < minimum_clusters:
        return NotEnoughData(
            RefusalReason.TOO_FEW_CLUSTERS,
            minimum_clusters - len(grouped),
            available=len(grouped),
            detail=f"At least {minimum_clusters} scenario-agent clusters are required.",
        )

    rate_differences: list[float] = []
    mean_differences: list[float] = []
    for baseline_items, candidate_items in grouped.values():
        baseline_rate = sum(item.rate for item in baseline_items) / len(baseline_items)
        candidate_rate = sum(item.rate for item in candidate_items) / len(candidate_items)
        baseline_mean = sum(item.value for item in baseline_items) / len(baseline_items)
        candidate_mean = sum(item.value for item in candidate_items) / len(candidate_items)
        rate_differences.append(candidate_rate - baseline_rate)
        mean_differences.append(candidate_mean - baseline_mean)

    if _constant(rate_differences) or _constant(mean_differences):
        return NotEnoughData(
            RefusalReason.NO_VARIANCE,
            1,
            available=len(grouped),
            detail="The paired cluster differences have no variance information.",
        )

    rate_interval = _bootstrap_cluster_means(tuple(rate_differences), confidence, replicates, seed)
    mean_interval = _bootstrap_cluster_means(tuple(mean_differences), confidence, replicates, seed + 1)
    if isinstance(rate_interval, NotEnoughData) or isinstance(mean_interval, NotEnoughData):
        return NotEnoughData(
            RefusalReason.NO_VARIANCE,
            1,
            available=len(grouped),
            detail="The paired cluster differences have no variance information.",
        )
    rate_p = _paired_sign_flip_p_value(tuple(rate_differences), seed + 2)
    mean_p = _paired_sign_flip_p_value(tuple(mean_differences), seed + 3)
    adjusted = holm_adjust((rate_p, mean_p))
    return PairedComparison(
        clusters=len(grouped),
        pairs=len(baseline_map),
        rate_difference=sum(rate_differences) / len(rate_differences),
        mean_difference=sum(mean_differences) / len(mean_differences),
        rate_interval=rate_interval,
        mean_interval=mean_interval,
        rate_p_value=rate_p,
        mean_p_value=mean_p,
        rate_adjusted_p_value=adjusted[0],
        mean_adjusted_p_value=adjusted[1],
        bootstrap_seed=seed,
        p_value_method=(
            "exact paired sign-flip over scenario-agent cluster differences "
            "through 16 clusters; deterministic Monte Carlo above 16"
        ),
    )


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
    """Return a normal-approximation repeat count for a proportion half-width."""

    precision = _positive_number(precision, "precision")
    _check_confidence(confidence)
    expected_rate = _probability(expected_rate, "expected_rate")
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    variance = expected_rate * (1 - expected_rate)
    return max(1, math.ceil((z * z * variance) / (precision * precision)))


def repeats_for_mean_precision(
    standard_deviation: float,
    precision: float,
    confidence: float = 0.95,
) -> int:
    """Return a normal-approximation repeat count for a mean half-width."""

    standard_deviation = _nonnegative_number(standard_deviation, "standard_deviation")
    precision = _positive_number(precision, "precision")
    _check_confidence(confidence)
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    return max(1, math.ceil((z * standard_deviation / precision) ** 2))


def repeats_for_precision(
    precision: float,
    confidence: float = 0.95,
    *,
    expected_rate: float = 0.5,
    standard_deviation: float | None = None,
) -> int:
    """Return repeats for a proportion or mean, based on the supplied variance model."""

    if standard_deviation is None:
        return repeats_for_proportion_precision(precision, confidence, expected_rate=expected_rate)
    return repeats_for_mean_precision(standard_deviation, precision, confidence)


def repeats_to_rule_out_failure_rate(limit: float, confidence: float = 0.95) -> int:
    """Return repeats so zero failures has an exact upper bound at or below ``limit``."""

    limit = _probability(limit, "limit")
    if limit == 0:
        raise ValueError("limit must be greater than zero")
    _check_confidence(confidence)
    return max(1, math.ceil(math.log1p(-confidence) / math.log1p(-limit)))


wilson = wilson_interval
spread = summarize_repeats
required_repeats = repeats_for_precision


def _bootstrap_cluster_means(
    cluster_values: tuple[float, ...], confidence: float, replicates: int, seed: int
) -> BootstrapInterval | NotEnoughData:
    if len(cluster_values) < 2:
        return NotEnoughData(
            RefusalReason.TOO_FEW_CLUSTERS,
            2 - len(cluster_values),
            available=len(cluster_values),
            detail="At least two scenario-agent clusters are required.",
        )
    if _constant(cluster_values):
        return NotEnoughData(
            RefusalReason.NO_VARIANCE,
            1,
            available=len(cluster_values),
            detail="The clusters have no variance information.",
        )
    stream = _SeedStream(seed)
    samples: list[float] = []
    count = len(cluster_values)
    for _ in range(replicates):
        samples.append(sum(cluster_values[stream.index(count)] for _ in range(count)) / count)
    alpha = (1 - confidence) / 2
    return BootstrapInterval(
        estimate=sum(cluster_values) / count,
        lower=_quantile(sorted(samples), alpha),
        upper=_quantile(sorted(samples), 1 - alpha),
        confidence=confidence,
        replicates=replicates,
        seed=seed,
        clusters=count,
    )


def _paired_sign_flip_p_value(differences: tuple[float, ...], seed: int) -> float:
    count = len(differences)
    observed = abs(sum(differences) / count)
    if count <= 16:
        extreme = 0
        total = 1 << count
        for mask in range(total):
            signed = sum(
                difference if mask & (1 << index) else -difference
                for index, difference in enumerate(differences)
            ) / count
            if abs(signed) >= observed - 1e-15:
                extreme += 1
        return extreme / total
    stream = _SeedStream(seed)
    simulations = 20_000
    extreme = 0
    for _ in range(simulations):
        signed = sum(
            difference if stream.next_u64() & 1 else -difference for difference in differences
        ) / count
        if abs(signed) >= observed - 1e-15:
            extreme += 1
    return (extreme + 1) / (simulations + 1)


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


def _constant(values: Sequence[float]) -> bool:
    return all(value == values[0] for value in values[1:])


def _count(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _finite_number(value: float, name: str) -> float:
    try:
        finite = math.isfinite(value)
    except (OverflowError, TypeError):
        finite = False
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not finite:
        raise ValueError(f"{name} must be a finite number")
    return float(value)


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


def _check_replicates(replicates: int) -> None:
    if isinstance(replicates, bool) or not isinstance(replicates, int) or replicates < 100:
        raise ValueError("replicates must be an integer of at least 100")


def _check_seed(seed: int) -> None:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")


__all__ = [
    "BootstrapInterval",
    "ClusterValue",
    "Measurement",
    "NotEnoughData",
    "PairedComparison",
    "RateEstimate",
    "RefusalReason",
    "Seed",
    "SpreadSummary",
    "WilsonInterval",
    "ZeroFailureBound",
    "assess_failure_rate",
    "assess_proportion",
    "cluster_bootstrap",
    "holm_adjust",
    "holm_adjust_named",
    "paired_comparison",
    "repeats_for_mean_precision",
    "repeats_for_precision",
    "repeats_for_proportion_precision",
    "repeats_to_rule_out_failure_rate",
    "required_repeats",
    "spread",
    "summarize_repeats",
    "wilson",
    "wilson_interval",
    "zero_failure_upper_bound",
]
