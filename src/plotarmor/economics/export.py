"""Stable JSON and CSV exports of an economics summary."""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.economics.summary import EconomicsSummary

EXPORT_SCHEMA_VERSION = "plotarmor.economics-export/v1"
CSV_COLUMNS = (
    "schema_version",
    "run_ids",
    "attempts",
    "successes",
    "unknown_runs",
    "unknown_run_ids",
    "unknown_cost_runs",
    "unknown_cost_run_ids",
    "useful_microusd",
    "retry_microusd",
    "duplicate_microusd",
    "fallback_microusd",
    "total_microusd",
    "total_is_lower_bound",
    "cost_per_success_microusd",
    "limit_microusd",
    "infrastructure_microusd",
    "infrastructure_rule",
)
_NEGATIVE_NUMBER = re.compile(r"-\d+(?:\.\d+)?")
_DANGEROUS_START = ("=", "+", "-", "@", "\t")


def safe_csv_cell(value: Any) -> str:
    """Make a cell harmless for spreadsheets, while real negative numbers stay numbers."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        raise ContractError("csv_cell", "must not use floating point")
    if not isinstance(value, str):
        raise ContractError(
            "csv_cell", "must be text, a whole number, a boolean or None"
        )
    if value.startswith(_DANGEROUS_START):
        if _NEGATIVE_NUMBER.fullmatch(value):
            return value
        return "'" + value
    return value


def _id_cell(ids: list[str]) -> str:
    return json.dumps(ids, ensure_ascii=False, separators=(",", ":"))


def _require_summary(summary: Any) -> EconomicsSummary:
    if not isinstance(summary, EconomicsSummary):
        raise ContractError("export", "must be an EconomicsSummary")
    return summary


def export_json(summary: EconomicsSummary) -> str:
    """The summary and its per-run rows as deterministic JSON."""
    document = {"schema_version": EXPORT_SCHEMA_VERSION, **_require_summary(summary).to_dict()}
    return json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def export_csv(summary: EconomicsSummary) -> str:
    """The summary as one CSV row with fixed columns and a schema version."""
    data = _require_summary(summary).to_dict()
    infrastructure = data["infrastructure"]
    row = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "run_ids": _id_cell(data["run_ids"]),
        "attempts": data["attempts"],
        "successes": data["successes"],
        "unknown_runs": data["unknown_runs"],
        "unknown_run_ids": _id_cell(data["unknown_run_ids"]),
        "unknown_cost_runs": data["unknown_cost_runs"],
        "unknown_cost_run_ids": _id_cell(data["unknown_cost_run_ids"]),
        "useful_microusd": data["useful_microusd"],
        "retry_microusd": data["retry_microusd"],
        "duplicate_microusd": data["duplicate_microusd"],
        "fallback_microusd": data["fallback_microusd"],
        "total_microusd": data["total_microusd"],
        "total_is_lower_bound": data["total_is_lower_bound"],
        "cost_per_success_microusd": data["cost_per_success_microusd"],
        "limit_microusd": data["limit_microusd"],
        "infrastructure_microusd": (
            None if infrastructure is None else infrastructure["amount_microusd"]
        ),
        "infrastructure_rule": None if infrastructure is None else infrastructure["rule"],
    }
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    writer.writerow([safe_csv_cell(row[column]) for column in CSV_COLUMNS])
    return out.getvalue()
