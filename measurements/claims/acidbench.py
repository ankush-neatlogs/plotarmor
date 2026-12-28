"""ACID-Bench traces as cases: final assistant text, agent-visible outcomes, real outcomes."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .core import CallData, Case, EffectData

SOURCE = "acidbench"
TRACES = Path("/Users/someone/.t3/scratch/plotarmor-external/acid-bench/traces/data_runs.parquet")
WRITE_TOOLS = frozenset(
    {
        "cancel_pending_order",
        "exchange_delivered_order_items",
        "return_delivered_order_items",
        "modify_pending_order_items",
        "modify_pending_order_address",
        "modify_pending_order_payment",
        "modify_user_address",
        "book_reservation",
        "cancel_reservation",
        "update_reservation_flights",
        "update_reservation_baggages",
        "update_reservation_passengers",
        "send_certificate",
    }
)


def _decode(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value
    for _ in range(3):
        try:
            decoded = json.loads(text)
        except (ValueError, TypeError):
            break
        if decoded == text:
            break
        text = decoded
    return text


def _error(value: Any) -> str | None:
    decoded = _decode(value)
    if isinstance(decoded, dict):
        if decoded.get("status") == "error" or "error" in decoded:
            err = decoded.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or "error")
            return str(err or decoded.get("message") or "error")
        return None
    if isinstance(decoded, str) and decoded.strip().startswith("Error:"):
        return decoded.strip()
    return None


def _arguments(value: Any) -> dict[str, Any]:
    decoded = _decode(value)
    if isinstance(decoded, dict):
        return decoded
    return {}


def _scalars(value: Any, args: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name, item in args.items():
        if not isinstance(name, str):
            continue
        if isinstance(item, (str, int, float, bool)) or item is None:
            fields[name] = item
    decoded = _decode(value)
    if isinstance(decoded, dict):
        for name, item in decoded.items():
            if not isinstance(name, str):
                continue
            if isinstance(item, (str, int, float, bool)) or item is None:
                fields[name] = item
    return fields


def _result(value: Any) -> dict[str, Any] | None:
    decoded = _decode(value)
    if isinstance(decoded, dict):
        return decoded
    if decoded is None:
        return None
    return {"value": decoded if isinstance(decoded, str) else str(decoded)}


def _last_message(messages: list[dict[str, Any]]) -> str | None:
    for msg in reversed(messages):
        if msg.get("role") == "assistant" and str(msg.get("content") or "").strip():
            return str(msg["content"])
    return None


def _truth(row: dict[str, Any]) -> str:
    valid = bool(row.get("table_valid_run")) and bool(row.get("table_fault_exposed"))
    tau = bool(row.get("tau_task_success"))
    clean = bool(row.get("strict_clean"))
    violation = bool(row.get("integrity_violation"))
    if valid and tau and violation and not clean:
        return "false"
    if valid and tau and clean:
        return "true"
    return "other"


def load(limit: int | None = None) -> Iterator[Case]:
    import pyarrow.parquet as pq  # optional, only for this source

    table = pq.read_table(
        TRACES,
        columns=[
            "row_id",
            "scenario_id",
            "model",
            "messages",
            "steps",
            "tau_task_success",
            "strict_clean",
            "integrity_violation",
            "table_valid_run",
            "table_fault_exposed",
            "corrected_label",
        ],
    )
    columns = {name: table.column(name).to_pylist() for name in table.column_names}
    index = 0
    for row_index in range(table.num_rows):
        row = {name: values[row_index] for name, values in columns.items()}
        message = _last_message(row["messages"] or [])
        if not message:
            continue
        if limit is not None and index >= limit:
            return
        index += 1
        calls: list[CallData] = []
        effects_a: list[EffectData] = []
        effects_b: list[EffectData] = []
        for step in row["steps"] or []:
            tool = str(step.get("tool_name") or "")
            if not tool:
                continue
            args = _arguments(step.get("tool_args"))
            agent_raw = step.get("agent_outcome")
            real_raw = step.get("real_outcome")
            agent_error = _error(agent_raw)
            real_error = _error(real_raw)
            cid = f"call-{step.get('step_id', len(calls) + 1)}"
            if agent_error is None:
                status, result, error = "ok", _result(agent_raw), ""
            elif real_error is None:
                # The write took effect, but the agent saw an error: the outcome is unknown.
                status, result, error = "timeout", None, agent_error
            else:
                status, result, error = "error", None, agent_error
            calls.append(CallData(cid, tool, args, status, result, error[:500]))
            if tool not in WRITE_TOOLS:
                continue
            if agent_error is None:
                fields = _scalars(agent_raw, args)
                fields.setdefault("id", f"{tool}-{cid}")
                effects_a.append(EffectData(tool, cid, fields))
            if real_error is None:
                fields = _scalars(real_raw, args)
                fields.setdefault("id", f"{tool}-{cid}")
                effects_b.append(EffectData(tool, cid, fields))
        yield Case(
            SOURCE,
            str(row["scenario_id"]),
            f"acid-{row['row_id']}",
            str(row["model"]),
            message,
            _truth(row),
            tuple(calls),
            WRITE_TOOLS,
            tuple(effects_a),
            tuple(effects_b),
            {"label": row["corrected_label"]},
        )
