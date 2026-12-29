"""Compare the measured p95 and memory values with the budgets of docs/architecture.md."""

from __future__ import annotations

from typing import Any

BUDGET_READ_OBSERVED_MS = 2.0
BUDGET_GUARD_WRITE_MS = 10.0
BUDGET_SERVICE_MS = 40.0
BUDGET_OPEN_RUN_BYTES = 1_048_576


class BudgetError(AssertionError):
    """A measured value exceeds the explicit overhead budget."""


def verify_budget(measured: float, budget: float, *, label: str) -> None:
    if measured > budget:
        raise BudgetError(f"{label}: p95 {measured} exceeds budget {budget}")


def _status(measured: float | None, budget: float | None) -> str:
    if measured is None or budget is None:
        return "not assessed"
    return "met" if measured <= budget else "not met"


def _row(
    check: str,
    measured: float | None,
    budget: float | None,
    unit: str,
    *,
    note: str = "",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "check": check,
        "measured": measured,
        "budget": budget,
        "unit": unit,
        "status": _status(measured, budget),
    }
    if note:
        row["note"] = note
    return row


def budget_rows(
    per_call: dict[str, Any],
    per_run: dict[str, Any],
    memory: dict[str, Any],
) -> list[dict[str, Any]]:
    def p95(scenario: str, key: str = "added") -> float:
        return float(per_call[scenario][key]["p95_ms"])

    return [
        _row("read in observe mode, added p95", p95("read_observe"), BUDGET_READ_OBSERVED_MS, "ms"),
        _row(
            "write in observe mode, added p95",
            p95("write_observe"),
            BUDGET_READ_OBSERVED_MS,
            "ms",
        ),
        _row(
            "write in guard mode with SQLite claims, added p95",
            p95("write_guard"),
            BUDGET_GUARD_WRITE_MS,
            "ms",
        ),
        _row(
            "repeated write answered from record, added p95",
            p95("write_replay"),
            BUDGET_GUARD_WRITE_MS,
            "ms",
        ),
        _row(
            "write with read-back, added without tool read-back, p95",
            p95("write_read_back", "added_without_read_back"),
            BUDGET_GUARD_WRITE_MS,
            "ms",
            note="The tool read-back is time of the user's system and is excluded here.",
        ),
        _row(
            "tool read-back alone, p95",
            p95("write_read_back", "read_back_alone"),
            None,
            "ms",
            note="Time of the user's system. It is not PlotArmor overhead.",
        ),
        _row(
            "write per run, added total p95",
            float(per_run["added_total"]["p95_ms"]),
            None,
            "ms",
            note="One run has opening, 10 read calls, closing, record read and check_run.",
        ),
        _row(
            "guarded write with service in the same region, p95",
            None,
            BUDGET_SERVICE_MS,
            "ms",
            note="This harness uses local stores only and measures no service.",
        ),
        _row(
            "memory per open run",
            float(memory["open_runs"]["bytes_per_open_run"]),
            BUDGET_OPEN_RUN_BYTES,
            "bytes",
            note="Measured with 32 open runs in a fresh process.",
        ),
    ]


def budget_table(rows: list[dict[str, Any]]) -> str:
    lines = ["| Check | Measured | Budget | Status |", "|---|---:|---:|---|"]
    for row in rows:
        measured = "n/a" if row["measured"] is None else f"{row['measured']:.3f}"
        budget = "n/a" if row["budget"] is None else f"{row['budget']:.3f}"
        if row["unit"] == "bytes":
            measured = "n/a" if row["measured"] is None else f"{row['measured'] / 1024:.1f} KiB"
            budget = "n/a" if row["budget"] is None else f"{row['budget'] / 1024:.0f} KiB"
        else:
            measured += " ms" if row["measured"] is not None else ""
            budget += " ms" if row["budget"] is not None else ""
        lines.append(f"| {row['check']} | {measured} | {budget} | {row['status']} |")
    return "\n".join(lines)
