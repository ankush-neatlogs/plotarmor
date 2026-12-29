"""What a paid run used, from its ledger, in a form that is kept in this repository.

    python -m measurements.ledgers LEDGER...

Prints one JSON object for each ledger. `known_usd` is the use that the provider reported, at list prices. A
request that failed has no reported use: the ledger holds its largest possible cost, which `held_usd` adds up.
Neither is a bill.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def summary(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    records = [json.loads(line) for line in data.splitlines()]
    settled = [record for record in records if record.get("kind", "settle") == "settle"]
    known = [record for record in settled if record.get("known", True)]
    reserves = {record["reservation"]: record for record in records if record.get("kind") == "reserve"}
    for record in settled:
        reserves.pop(record.get("reservation"), None)
    at = sorted(record["at"] for record in records)
    return {
        "file": path.name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "from": _utc(at[0]),
        "to": _utc(at[-1]),
        "requests": len(settled),
        "without_reported_use": len(settled) - len(known),
        "known_usd": round(sum(record["usd"] for record in known), 4),
        "held_usd": round(sum(record["usd"] for record in settled if not record.get("known", True)), 4),
        "open_reservations": len(reserves),
        "reserved_usd": round(sum(record["usd"] for record in reserves.values()), 4),
    }


def requests(paths: Iterable[Path]) -> str:
    """For a report: how many requests there were, and how many the provider refused or broke off."""
    reasons: Counter[str] = Counter()
    asked = 0
    try:
        for path in paths:
            for record in map(json.loads, path.read_text(encoding="utf-8").splitlines()):
                asked += record["kind"] == "reserve"
                if record["kind"] == "settle" and not record["known"]:
                    reasons[record["note"] or "no reason"] += 1
    except (OSError, ValueError, KeyError) as error:
        return f"requests: not assessed, because the ledger cannot be read ({type(error).__name__})"
    if not asked:
        return "requests: not assessed, because no ledger is there"
    said = ", ".join(f"{count} {reason}" for reason, count in sorted(reasons.items()))
    return f"requests: {asked}, of which {reasons.total()} were refused or failed{f' ({said})' if said else ''}"


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


if __name__ == "__main__":
    print(json.dumps([summary(Path(name)) for name in sys.argv[1:]], indent=2))
