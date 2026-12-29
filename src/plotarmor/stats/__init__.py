"""The statistics of the benchmark. docs/statistics.md says which function each gate calls."""

from ._base import MINIMUM_RUNS, MINIMUM_SCENARIOS, Measurement, NotEnoughData, PairKey, RefusalReason
from .comparison import (
    EXACT_SIGN_FLIP_SCENARIOS,
    SIGN_FLIP_DRAWS,
    SIGN_FLIP_SEED,
    Comparison,
    Interval,
    by_agent,
    paired_difference,
    paired_disagreement_change,
    paired_ratio,
    paired_variance_change,
)
from .drift import MINIMUM_REPEATS, Drift, PathDrift, drift, path_drift
from .gates import Direction, GateResult, HolmAdjustment, Verdict, gate, holm_adjust
from .planning import (
    independent_runs_for_rate_precision,
    independent_runs_to_rule_out_rate,
    independent_values_for_mean_precision,
)
from .rates import EventRate, Proportion, SpreadSummary, event_rate, proportion, summarize_repeats

__all__ = [
    "EXACT_SIGN_FLIP_SCENARIOS",
    "MINIMUM_RUNS",
    "MINIMUM_SCENARIOS",
    "SIGN_FLIP_DRAWS",
    "SIGN_FLIP_SEED",
    "Comparison",
    "Direction",
    "EventRate",
    "GateResult",
    "HolmAdjustment",
    "Interval",
    "Measurement",
    "NotEnoughData",
    "PairKey",
    "Proportion",
    "RefusalReason",
    "SpreadSummary",
    "Verdict",
    "by_agent",
    "event_rate",
    "gate",
    "holm_adjust",
    "independent_runs_for_rate_precision",
    "independent_runs_to_rule_out_rate",
    "independent_values_for_mean_precision",
    "paired_difference",
    "paired_disagreement_change",
    "paired_ratio",
    "paired_variance_change",
    "proportion",
    "summarize_repeats",
    "MINIMUM_REPEATS",
    "Drift",
    "PathDrift",
    "drift",
    "path_drift",
]
