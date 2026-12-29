"""The committed plans, as they are once the commit of the second Shield is filled in."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

from measurements import plans

SHIELD = "7" * 40
TREES = {"src/plotarmor/shield": SHIELD, "src/plotarmor/runtime": "8" * 40, "src/plotarmor": "9" * 40}


def noted(benchmark: str, model: str) -> dict[str, Any]:
    """What a run on the second Shield notes beside its commit and its side."""
    (plan,) = [p for p in plans.load() if (p.benchmark, p.model, p.shield) == (benchmark, model, "second")]
    return {"trees": TREES, "plan_sha256": plan.plan_sha256}


def reconciled_ledger(path: Path, *, rows: list[dict[str, Any]] | None = None) -> None:
    """Write synthetic reserve, settlement, and provider-use evidence."""
    rows = rows or [
        {
            "at": 1.0,
            "kind": "reserve",
            "reservation": "reservation-1",
            "usd": 8.0,
            "request_bytes": 2_000_000,
            "budget": {"model": "synthetic/model-a", "cap": 100.0, "in": 1.0, "out": 2.0, "max": 3_000_000},
        },
        {
            "at": 2.0,
            "kind": "settle",
            "reservation": "reservation-1",
            "usd": 8.0,
            "known": True,
            "note": "",
            "input_tokens": 2_000_000,
            "output_tokens": 3_000_000,
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    name = path.name.removesuffix(".ledger.jsonl")
    usage = path.with_name(f"{name}.usage.jsonl")
    usage.write_text(
        json.dumps(
            {
                "id": "response-1",
                "reservation": "reservation-1",
                "model": "synthetic/model-a",
                "input_tokens": 2_000_000,
                "output_tokens": 3_000_000,
            }
        )
        + "\n",
        encoding="utf-8",
    )


@contextmanager
def pinned(commit: str | None, stop_at: str | None = None) -> Iterator[None]:
    data = json.loads(plans.FILE.read_text(encoding="utf-8"))
    data["shields"]["second"]["commit"] = commit
    data["shields"]["second"]["shield_tree"] = None if commit is None else SHIELD
    if stop_at:
        data["shields"]["second"]["stop_at"] = stop_at
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "plans.json")
        file.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.object(plans, "FILE", file):
            yield
