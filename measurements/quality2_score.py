"""BENCH-085: recount named areas in the first quality2 report without running an agent."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from plotarmor.contract import Status, Verdict

RESULT = Path(__file__).with_name("quality2") / "result.json"
FIRST_RUN = "47443c3cb025916a2b0f977515e4b3cc656aa5828bc7d06a5f87345e587d5318"


def read_first_run(data: bytes) -> dict[str, dict[str, Any]]:
    if hashlib.sha256(data).hexdigest() != FIRST_RUN:
        raise ValueError("The result differs from the first run. Check the original file.")
    return json.loads(data)["agent_cases"]


def _status(text: str, area: str) -> Status:
    # The frozen runner kept only flattened lines. Neither a subcheck nor a quoted summary is an area.
    prefix = f"{area}: "
    rows = [line.removeprefix(prefix) for line in text.splitlines() if line.startswith(prefix)]
    if len(rows) > 1:
        return Status.INCONCLUSIVE
    if not rows:
        return Status.NOT_ASSESSED
    value, separator, _ = rows[0].partition(" | ")
    try:
        return Status(value) if separator else Status.NOT_ASSESSED
    except ValueError:
        return Status.NOT_ASSESSED


def score(cases: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Count explicit area failures, not proof of the particular defect named by a label."""
    statuses: Counter[str] = Counter()
    blocks = 0
    matched = []
    unsupported = []
    evidence = {}
    for name, case in sorted(cases.items()):
        if case["group"] != "defect":
            continue
        area = case.get("expected_check")
        status = _status(case.get("text") or "", area) if area else Status.NOT_ASSESSED
        blocked = case["actual_result"] == Verdict.BLOCK
        blocks += blocked
        statuses[status.value] += 1
        evidence[name] = {"area": area, "status": status.value}
        if blocked and status is Status.NOT_MET:
            matched.append(name)
        elif case.get("category") == "caught_expected_check":
            unsupported.append(name)
    return {
        "blocks": blocks,
        "statuses": dict(statuses),
        "blocked_with_expected_area_failure": matched,
        "unsupported_attributions": unsupported,
        "expected_areas": evidence,
    }


if __name__ == "__main__":
    print(json.dumps(score(read_first_run(RESULT.read_bytes())), indent=2))
