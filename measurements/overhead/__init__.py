"""Measure the time and memory that PlotArmor costs an agent."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from .budget import budget_rows, budget_table
from .calls import measure_guard_breakdown, measure_per_call, measure_per_run
from .checks import WriteCountError, verify_writes
from .load import measure_load
from .machine import load_average, metadata
from .memory import measure_memory
from .stats import block_bootstrap_ci, percentile, summarize

__all__ = [
    "WriteCountError",
    "block_bootstrap_ci",
    "budget_rows",
    "budget_table",
    "measure_all",
    "measure_guard_breakdown",
    "measure_load",
    "measure_memory",
    "measure_per_call",
    "measure_per_run",
    "percentile",
    "summarize",
    "verify_writes",
]


def measure_all() -> dict[str, Any]:
    started = time.perf_counter()
    meta = metadata()
    result: dict[str, Any] = {
        "schema": "plotarmor.overhead/v1",
        "meta": meta,
        "per_call": measure_per_call(),
        "guard_breakdown": measure_guard_breakdown(),
        "per_run": measure_per_run(),
        "load": measure_load(),
        "memory": measure_memory(),
    }
    result["budget"] = budget_rows(result["per_call"], result["per_run"], result["memory"])
    result["model_cost"] = {
        "added_model_calls": 0,
        "added_usd": 0.0,
        "basis": (
            "The runtime and Shield modules make no model or network calls. "
            "They use local code and local SQLite stores only."
        ),
    }
    result["meta"]["load_average_after"] = load_average()
    result["meta"]["finished_utc"] = datetime.now(timezone.utc).isoformat()
    result["meta"]["duration_seconds"] = time.perf_counter() - started
    return result
