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
    agent: str,
    question: str,
    fault: str,
    runs_per_side: int,
    criterion: str,
    base_outcome: Mapping[str, Any],
    head_outcome: Mapping[str, Any],
    outcome: str,
    direction: str,
    source: str = "plotarmor",
    model: str = "scripted agent",
    harness: str = "Real: the code of both commits. Made up: the agent's model, the payment system and the lost answer.",
    manual: bool = True,
    faults: list[str] | None = None,
    right_means: str = "",
    artifacts: list[str] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build the public compare record in one place."""
    record: dict[str, Any] = {
        "id": identifier,
        "scenario": scenario,
        "base": base,
        "head": head,
        "agent": agent,
        "question": question,
        "fault": fault,
        "runs_per_side": runs_per_side,
        "criterion": criterion,
        "base_outcome": dict(base_outcome),
        "head_outcome": dict(head_outcome),
        "outcome": outcome,
        "manual": manual,
        "direction": direction,
        "source": source,
        "model": model,
        "harness": harness,
        "faults": list(faults or ()),
        "right_means": right_means,
        "artifacts": list(artifacts or ()),
        "schema_version": SCHEMA,
    }
    record.update(extra)
    return record


def text(record: Mapping[str, Any], path: Path) -> str:
    """Format the small terminal table."""
    base = record["base_outcome"]
    head = record["head_outcome"]
    shown_path = _display_path(path)
    lines = [
        f"Scenario: {record['scenario']}",
        f"Fault injected: {record['fault']}",
        f"Tool contracts: {record.get('contract_note', 'not compared.')}",
        "",
        "Side  right  wrong  errors  other",
        f"base  {base['right']:>5}  {base['wrong']:>5}  {base['errors']:>6}  {base['other']:>5}",
        f"head  {head['right']:>5}  {head['wrong']:>5}  {head['errors']:>6}  {head['other']:>5}",
        "",
        f"Outcome: {record['outcome']} ({record['direction']})",
        f"Result: {shown_path}",
    ]
    return "\n".join(lines)


def _display_path(path: Path) -> str:
    current = Path.cwd().resolve()
    resolved = path.expanduser().resolve()
    try:
        return str(resolved.relative_to(current))
    except ValueError:
        return str(resolved)
