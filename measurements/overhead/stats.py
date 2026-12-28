"""Summary statistics and block bootstrap intervals for call measurements."""

from __future__ import annotations

import random
from collections.abc import Sequence


def _percentile_sorted(values: Sequence[float], q: float) -> float:
    if not values:
        raise ValueError("percentile needs at least one value")
    if len(values) == 1:
        return float(values[0])
    position = (len(values) - 1) * q / 100.0
    low = int(position)
    high = min(low + 1, len(values) - 1)
    frac = position - low
    return float(values[low] * (1.0 - frac) + values[high] * frac)


def percentile(values: Sequence[float], q: float) -> float:
    return _percentile_sorted(sorted(values), q)


def block_bootstrap_ci(
    values: Sequence[float],
    block_size: int,
    q: float,
    *,
    resamples: int = 500,
    seed: int = 20260412,
) -> list[float]:
    """95% interval for the q-th percentile, by resampling consecutive blocks of calls."""
    if block_size <= 0:
        raise ValueError("block_size must be positive")
    if not values:
        raise ValueError("bootstrap needs at least one value")
    blocks = [list(values[i : i + block_size]) for i in range(0, len(values), block_size)]
    rng = random.Random(seed)
    stats: list[float] = []
    for _ in range(resamples):
        sample: list[float] = []
        for _ in range(len(blocks)):
            sample.extend(rng.choice(blocks))
        sample.sort()
        stats.append(_percentile_sorted(sample, q))
    stats.sort()
    return [_percentile_sorted(stats, 2.5), _percentile_sorted(stats, 97.5)]


def summarize(
    values: Sequence[float],
    block_size: int,
    *,
    resamples: int = 500,
    seed: int = 20260412,
) -> dict[str, object]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "p50_ms": _percentile_sorted(ordered, 50),
        "p95_ms": _percentile_sorted(ordered, 95),
        "p99_ms": _percentile_sorted(ordered, 99),
        "ci95_p50_ms": block_bootstrap_ci(
            values, block_size, 50, resamples=resamples, seed=seed
        ),
        "ci95_p95_ms": block_bootstrap_ci(
            values, block_size, 95, resamples=resamples, seed=seed + 1
        ),
    }
