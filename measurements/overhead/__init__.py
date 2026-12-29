"""Measure the time and memory that PlotArmor costs an agent."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .budget import BudgetError, budget_rows, budget_table, verify_budget
from .calls import (
    measure_guard_breakdown,
    measure_mcp_adapter,
    measure_per_call,
    measure_per_run,
    measure_receipt_checks,
)
from .checks import WriteCountError, verify_writes
from .load import measure_load, measure_show_queries, measure_store_throughput
from .machine import load_average, metadata
from .memory import measure_memory
from .stats import block_bootstrap_ci, percentile, summarize

__all__ = [
    "BudgetError",
    "WriteCountError",
    "block_bootstrap_ci",
    "budget_rows",
    "budget_table",
    "measure_all",
    "measure_guard_breakdown",
    "measure_load",
    "measure_memory",
    "measure_mcp_adapter",
    "measure_per_call",
    "measure_per_run",
    "measure_receipt_checks",
    "measure_rehearsal",
    "measure_store_throughput",
    "measure_show_queries",
    "percentile",
    "summarize",
    "verify_budget",
    "verify_writes",
]


def measure_rehearsal(path: str | Path | None = None) -> dict[str, Any]:
    """Summarize recorded scripted rehearsal cost without rerunning it."""
    source = Path(path or Path.home() / ".t3/scratch/plotarmor-external/full-product/rehearsal-deepseek-1214/bench/runs.jsonl")
    if not source.is_file():
        return {"status": "not_assessed", "reason": "the recorded rehearsal is not available"}
    rows: dict[tuple[str, int, str], dict[str, Any]] = {}
    with source.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            rows[(str(row["scenario"]), int(row["repeat"]), str(row["subject"]))] = row
    result: dict[str, Any] = {
        "status": "measured",
        "source": source.parent.parent.name,
        "subjects": {},
        "machine": metadata(),
    }
    for subject in ("raw", "observe", "guard", "full"):
        if subject == "raw":
            values_ms = [0.0] * sum(1 for key in rows if key[2] == "raw")
            values_cost = [0.0] * len(values_ms)
            paired = len(values_ms)
        else:
            values_ms, values_cost = [], []
            for (scenario, repeat, current), candidate in rows.items():
                if current != subject:
                    continue
                baseline = rows.get((scenario, repeat, "raw"))
                if baseline is None or candidate.get("elapsed_ms") is None or baseline.get("elapsed_ms") is None:
                    continue
                if candidate.get("cost_microusd") is None or baseline.get("cost_microusd") is None:
                    continue
                values_ms.append(float(candidate["elapsed_ms"]) - float(baseline["elapsed_ms"]))
                values_cost.append(float(candidate["cost_microusd"]) - float(baseline["cost_microusd"]))
            paired = len(values_ms)
        if not values_ms:
            result["subjects"][subject] = {"status": "not_assessed", "paired": 0}
            continue
        block = 5 if len(values_ms) >= 5 else 1
        result["subjects"][subject] = {
            "status": "measured",
            "paired": paired,
            "elapsed_added_ms": {
                "median": percentile(values_ms, 50),
                "p95": percentile(values_ms, 95),
                "ci95_median": block_bootstrap_ci(values_ms, block, 50),
                "ci95_p95": block_bootstrap_ci(values_ms, block, 95),
            },
            "cost_added_microusd": {
                "median": percentile(values_cost, 50),
                "p95": percentile(values_cost, 95),
                "ci95_median": block_bootstrap_ci(values_cost, block, 50),
                "ci95_p95": block_bootstrap_ci(values_cost, block, 95),
            },
        }
    return result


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
        "mcp": measure_mcp_adapter(),
        "receipts": measure_receipt_checks(),
        "store_throughput": measure_store_throughput(),
        "show_queries": measure_show_queries(),
        "rehearsal": measure_rehearsal(),
    }
    result["machine"] = meta["machine"]
    result["mcp"]["machine"] = meta["machine"]
    result["mcp"]["calls"] = result["mcp"]["samples"]
    result["receipts"]["machine"] = meta["machine"]
    result["store_throughput"]["machine"] = meta["machine"]
    result["show_queries"]["machine"] = meta["machine"]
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
