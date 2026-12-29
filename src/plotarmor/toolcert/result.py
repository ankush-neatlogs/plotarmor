"""The result of one test: a plain record, with everything that is needed to work it out again."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import Any, Literal

from plotarmor.contract import ContractError, Status
from plotarmor.schema import (
    Check,
    ClaimName,
    ClaimResult,
    Event,
    Record,
    RecordType,
    RunEnded,
    RunOutcome,
    ToolDef,
    combine,
)
from plotarmor.toolcert.checks import Facts, assess


@dataclass(frozen=True, slots=True)
class ToolCertResult(Record):
    """`status` is `met` when every check that applies is met. Anything else is no certification.

    `left_behind` names the records that the test added, changed or deleted, or is None if nobody can
    tell. `effects` counts them, and counts a call as one if its effect could not be seen.
    """

    run_id: str
    environment: Literal["sandbox", "test"]
    tool: ToolDef
    status: Status
    checks: tuple[Check, ...]
    effects: int
    left_behind: tuple[str, ...] | None
    events: tuple[Event, ...]
    schema_version: Literal["plotarmor.toolcert/v1"] = "plotarmor.toolcert/v1"

    @classmethod
    def of(cls, events: tuple[Event, ...]) -> ToolCertResult:
        """Work out the result from the events alone."""
        facts, checks = Facts(events), assess(events)
        left = None if facts.left_behind is None else tuple(facts.left_behind)
        status = combine(check.status for check in checks)
        environment = facts.opening["environment"]
        return cls(
            facts.context.run_id, environment, facts.tool, status, checks, facts.effects, left, tuple(events)
        )

    @property
    def certified(self) -> bool:
        return self.status is Status.MET

    def admissible(self) -> bool:
        """Return true only when this result has complete evidence for benchmark admission."""
        try:
            self.verify()
            facts = Facts(self.events)
        except (ContractError, KeyError, TypeError, IndexError, ValueError):
            return False
        end = self.events[-1].body if self.events else None
        scope = (facts.context.org_id, facts.context.project_id, facts.context.run_id)
        return (
            self.certified
            and self.environment == "sandbox"
            and not facts.gap
            and isinstance(end, RunEnded)
            and end.outcome is RunOutcome.COMPLETED
            and not end.lost_events
            and all(
                event.seq == index
                and (event.org_id, event.project_id, event.run_id) == scope
                for index, event in enumerate(self.events, 1)
            )
        )

    def check(self, name: str) -> Check:
        """`name` with or without "toolcert." in front."""
        return next(c for c in self.checks if c.check.removeprefix("toolcert.") == name.removeprefix("toolcert."))

    def verify(self) -> None:
        """Raise ContractError unless the events still give exactly this result, and every reference
        still points at the value that was cited."""
        facts = Facts(self.events)
        if facts.opening.get("format") == "plotarmor.toolcert-events/v1":
            raise ContractError("checks", "This older record cannot prove which probes ran. Run ToolCert again.")
        if ToolCertResult.of(self.events) != self:
            raise ContractError("checks", "do not follow from the events")
        records = {str(event.seq): event.to_dict() for event in self.events}
        for check in self.checks:
            for ref in check.evidence:
                in_definition = ref.record_type is RecordType.TOOL_DEFINITION
                ref.verify(self.tool.to_dict() if in_definition else records[ref.record_id])

    def text(self) -> str:
        """For a person."""
        word = "CERTIFIED" if self.certified else "NOT CERTIFIED"
        lines = [f"{self.tool.name}, version {self.tool.version}: {word}", ""]
        for check in self.checks:
            mark, title = _MARKS[check.status], _TITLES[check.check.removeprefix("toolcert.")]
            summary = check.summary
            if check.missing:
                summary += f" Missing: {'; '.join(check.missing)}."
            lines += textwrap.wrap(
                summary, 110, initial_indent=f"  {mark:<5}{title:<16}", subsequent_indent=" " * 23
            )
        lines += ["", _left(self)]
        return "\n".join(lines)


def claim(results: tuple[ToolCertResult, ...]) -> ClaimResult:
    """The ToolCert claim of an agent: all checks of all its tools together."""
    checks = tuple(check for result in results for check in result.checks)
    return ClaimResult(ClaimName.TOOLCERT, combine(check.status for check in checks), checks)


_MARKS: dict[Any, str] = {
    Status.MET: "ok",
    Status.NOT_MET: "FAIL",
    Status.INCONCLUSIVE: "??",
    Status.NOT_ASSESSED: "open",
    Status.NOT_APPLICABLE: "n/a",
}
_TITLES = {
    "schema": "Input",
    "output": "Output",
    "errors": "Errors",
    "timeout": "Time limit",
    "idempotency": "Repeats",
    "read_back": "Read-back",
    "side_effect": "Side effect",
    "permissions": "Permissions",
    "auth": "Credentials",
    "pagination": "Pages",
    "rate_limits": "Rate limit",
}


def _left(result: ToolCertResult) -> str:
    where = f"the {result.environment}"
    if result.left_behind is None:
        return f"Nobody can tell what the test left behind in {where}: give `state` or `read_back`."
    if not result.left_behind:
        return f"The test left nothing behind in {where}."
    names = result.left_behind
    more = f" and {len(names) - 10} more" if len(names) > 10 else ""
    return f"The test left this behind in {where}: {', '.join(names[:10])}{more}."
