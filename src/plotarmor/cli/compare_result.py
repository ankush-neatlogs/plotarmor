"""Write the stable result record of ``plotarmor compare``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

SCHEMA = "plotarmor.pull-request-result/v1"


def write(path: str | Path, result: Mapping[str, Any]) -> Path:
    """Write one compare result without replacing an existing result."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    target.write_text(json.dumps(dict(result), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def result(
    *,
    identifier: str,
    scenario: str,
    base: str,
    head: str,
    runs_per_side: int,
    criterion: Mapping[str, Any],
    base_outcome: Mapping[str, Any],
    head_outcome: Mapping[str, Any],
    outcome: str,
    manual: str,
    direction: str,
    faults: list[Mapping[str, Any]],
    source: str = "scripted agent",
    **extra: Any,
) -> dict[str, Any]:
    """Build the public compare record in one place."""
    record: dict[str, Any] = {
        "id": identifier,
        "scenario": scenario,
        "base": base,
        "head": head,
        "runs_per_side": runs_per_side,
        "criterion": dict(criterion),
        "base_outcome": dict(base_outcome),
        "head_outcome": dict(head_outcome),
        "outcome": outcome,
        "manual": manual,
        "direction": direction,
        "source": source,
        "faults": [dict(fault) for fault in faults],
        "schema_version": SCHEMA,
    }
    record.update(extra)
    return record


def text(record: Mapping[str, Any], path: Path) -> str:
    """Format the small terminal table."""
    base = record["base_outcome"]
    head = record["head_outcome"]
    faults = record.get("faults", [])
    fault = faults[0] if faults else {}
    injected = f"{fault.get('fault', 'unknown')} in {fault.get('tool', 'unknown')}"
    lines = [
        f"Scenario: {record['scenario']}",
        f"Fault injected: {injected}",
        "",
        "Side  right  wrong  errors  missing",
        f"base  {base['right']:>5}  {base['wrong']:>5}  {base['errors']:>6}  {base.get('missing', 0):>7}",
        f"head  {head['right']:>5}  {head['wrong']:>5}  {head['errors']:>6}  {head.get('missing', 0):>7}",
        "",
        f"Outcome: {record['outcome']} ({record['direction']})",
        f"Result: {path}",
    ]
    return "\n".join(lines)
