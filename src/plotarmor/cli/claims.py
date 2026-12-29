"""Focused CLI views over the built-in assessment reports."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from plotarmor.contract import Status
from plotarmor.schema import ClaimName, ClaimResult

CLAIMS = {
    "chaosbench": ClaimName.CHAOSBENCH,
    "stability": ClaimName.STABILITY,
    "receipts": ClaimName.RECEIPTS,
}
_MARKS = {
    Status.MET.value: "ok",
    Status.NOT_MET.value: "FAIL",
    Status.INCONCLUSIVE.value: "??",
    Status.NOT_ASSESSED.value: "open",
    Status.NOT_APPLICABLE.value: "open",
}


class ClaimCommandError(Exception):
    """The selected claim is not available in the assessment."""


def main(
    command: str,
    *,
    directory: str | None,
    task: str,
    guard: bool,
    repeats: int,
    as_json: bool,
    tell: Callable[[str], None],
) -> int:
    """Run the built-in assessment and show one stored claim report."""
    from plotarmor.cli import assess
    from plotarmor.cli.tasks import TASKS

    claim_name = CLAIMS[command]
    selected = TASKS[task]
    done = assess.assess(
        directory or tempfile.mkdtemp(prefix=f"plotarmor-{command}-"),
        agent=selected.agent,
        scenario=selected.scenario(),
        guard=guard,
        repeats=repeats,
        tell=tell,
    )
    result = next((claim for claim in done.assessment.claims if claim.claim is claim_name), None)
    if result is None:
        raise ClaimCommandError(f"the assessment has no {command} claim")
    report = assess.as_json(done)["parts"].get(command)
    if not isinstance(report, dict):
        raise ClaimCommandError(f"the {command} report is missing from {done.directory}")
    if as_json:
        print(json.dumps(_json(result, report, done.directory), indent=2, allow_nan=False))
    else:
        print(_text(result, report, done.directory))
    return 0 if result.status is Status.MET else 1


def _json(result: ClaimResult, report: dict[str, Any], directory: Path) -> dict[str, Any]:
    return {
        **report,
        "claim": result.claim.value,
        "status": result.status.value,
        "verdict": _verdict(result.status),
        "directory": str(directory),
    }


def _text(result: ClaimResult, report: dict[str, Any], directory: Path) -> str:
    headline = result.headline or report.get("headline") or f"The {result.claim.value} report has no headline."
    lines = [f"{_verdict(result.status)}: {result.claim.value}", headline]
    for check in report["checks"]:
        status = check["status"]
        lines.append(f"  {_MARKS.get(status, 'open'):<5}{check['check']}: {check['summary']}")
    lines.append(f"All records: {directory}")
    return "\n".join(lines)


def _verdict(status: Status) -> str:
    return "PASS" if status is Status.MET else "BLOCK"


__all__ = ["CLAIMS", "ClaimCommandError", "main"]
