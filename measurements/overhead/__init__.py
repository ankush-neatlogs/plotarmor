"""Measure the time that PlotArmor costs an agent for calls and runs."""

from __future__ import annotations

from .calls import measure_guard_breakdown, measure_per_call, measure_per_run
from .checks import WriteCountError, verify_writes
from .stats import block_bootstrap_ci, percentile, summarize

__all__ = [
    "WriteCountError",
    "block_bootstrap_ci",
    "measure_guard_breakdown",
    "measure_per_call",
    "measure_per_run",
    "percentile",
    "summarize",
    "verify_writes",
]
