"""The check engine. MVP-003 owns this file. The rules are in docs/contract.md."""

from __future__ import annotations

from plotarmor.contract import Run, RunResult


def check_run(run: Run) -> RunResult:
    """Check one recorded run. The same run always gives the same result."""
    raise NotImplementedError("MVP-003")
