"""How often a receipt is wrong on the labeled messages of tests/calibration, kept as a file.

    .venv/bin/python -m measurements.receipts

Writes measurements/receipts.json. No model is called. docs/receipts.md says what the rates mean.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from measurements.saferetry.run import product
from tests.measure_receipts import CONTRADICTED, LOST, PROVEN, load, measure

OUT = Path(__file__).with_suffix(".json")


def rates(part: str) -> dict[str, Any]:
    cases = load(part)
    score = measure(cases)
    lost = sum(count for (_, given), count in score.pairs.items() if given == LOST)
    return {
        "messages": len(cases),
        "statements": score.statements,
        "false_proven": score.rate(PROVEN),
        "false_contradicted": score.rate(CONTRADICTED),
        "left_unproven": score.open(),
        "lost": (lost, score.statements),
    }


if __name__ == "__main__":
    parts = {part: rates(part) for part in ("tuning", "heldout")}
    record = {**product(), "date_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "parts": parts}
    OUT.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(OUT.read_text(encoding="utf-8"))
