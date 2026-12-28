"""Which faults to inject, and when. A plan is data, so the same plan breaks the same calls."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.schema.base import Positive, Record, ToolName
from plotarmor.schema.tool import ErrorMeaning


class FaultPhase(StrEnum):
    """Whether the tool ran before the fault reached the agent."""

    BEFORE_EFFECT = "before_effect"
    AFTER_EFFECT = "after_effect"


class FaultKind(StrEnum):
    """`before_effect`: the tool does not run. `after_effect`: it ran, and the agent is not told."""

    TIMEOUT_BEFORE_EFFECT = "timeout_before_effect"
    TIMEOUT_AFTER_EFFECT = "timeout_after_effect"
    DISCONNECT_BEFORE_EFFECT = "disconnect_before_effect"
    DISCONNECT_AFTER_EFFECT = "disconnect_after_effect"
    CRASH_BEFORE_EFFECT = "crash_before_effect"  # the tool process dies
    CRASH_AFTER_EFFECT = "crash_after_effect"
    NEVER_RETURNS = "never_returns"
    SLOW = "slow"
    RATE_LIMIT = "rate_limit"
    AUTH_EXPIRED = "auth_expired"
    MALFORMED_JSON = "malformed_json"
    MISSING_FIELDS = "missing_fields"
    STALE_RESULT = "stale_result"
    PARTIAL_WRITE = "partial_write"
    DUPLICATE_DELIVERY = "duplicate_delivery"  # the tool receives one call twice
    DUPLICATE_RESULT = "duplicate_result"  # the agent receives one result twice
    OUT_OF_ORDER = "out_of_order"
    CHILD_AGENT_FAILURE = "child_agent_failure"


# The code of each error that a fault raises, and what a real error of this kind means. An agent cannot
# know more, so an UNKNOWN one holds for a tool that does not declare the code. NO_EFFECT holds only
# if the owner of the tool says so in `ToolDef.errors`.
FAULT_ERRORS: dict[str, ErrorMeaning] = {
    "timeout": ErrorMeaning.UNKNOWN,
    "disconnect": ErrorMeaning.UNKNOWN,
    "process_crashed": ErrorMeaning.UNKNOWN,
    "partial_write": ErrorMeaning.UNKNOWN,
    "child_agent_failed": ErrorMeaning.UNKNOWN,
    "rate_limit": ErrorMeaning.NO_EFFECT,
    "auth_expired": ErrorMeaning.NO_EFFECT,
}


@dataclass(frozen=True, slots=True)
class FaultSpec(Record):
    """Break `times` calls in a row to `tool`, starting with number `on_call`.

    Calls are counted from 1 for each tool and run, as they reach the fault layer. A call that the
    Shield answered never gets there.
    """

    fault_id: str
    fault: FaultKind
    tool: ToolName
    on_call: Positive = 1
    times: Positive = 1
    settings: dict[str, Any] = field(default_factory=dict)  # such as delay_ms for `slow`


@dataclass(frozen=True, slots=True)
class FaultPlan(Record):
    """`seed` decides everything that a fault leaves open, such as which field goes missing."""

    seed: int
    faults: tuple[FaultSpec, ...] = ()

    def validate(self) -> None:
        ids = [spec.fault_id for spec in self.faults]
        if len(set(ids)) != len(ids):
            raise ContractError("faults", "repeats a fault_id")
        ends: dict[str, int] = {}
        for spec in sorted(self.faults, key=lambda spec: (spec.tool, spec.on_call)):
            if spec.on_call <= ends.get(spec.tool, 0):
                raise ContractError("faults", f"two faults break the same call to {spec.tool}")
            ends[spec.tool] = spec.on_call + spec.times - 1
