"""The recorded events of a run. Everything PlotArmor reports is computed from them.

A run is an append-only list of events, numbered from 1 without gaps by its one recorder. A tool
call is two events: `tool_call`, stored before the call goes on, and `tool_result`. A call without a
result never ended, and no event is made up for it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from plotarmor.contract import ContractError, Effect, canonical_json
from plotarmor.schema.base import (
    FreeText,
    Positive,
    Record,
    Sha256,
    ToolName,
    copy_json,
    sha256_of,
)
from plotarmor.schema.faults import FaultKind, FaultPhase
from plotarmor.schema.run import RunContext
from plotarmor.schema.tool import ToolDef

EVENT_SCHEMA = "plotarmor.event/v1"
MAX_INLINE_BYTES = 256 * 1024


class PayloadState(StrEnum):
    COMPLETE = "complete"
    REDACTED = "redacted"  # `removed` lists what was taken out before storage
    TOO_LARGE = "too_large"  # not stored here. `sha256` identifies the original
    NOT_JSON = "not_json"  # a Python object with no JSON form


@dataclass(frozen=True, slots=True)
class Payload(Record):
    """Data from outside, with an honest note of what is missing. Evidence that needs a missing part
    is `not_assessed`."""

    state: PayloadState
    value: Any
    removed: tuple[str, ...] = ()
    sha256: Sha256 | None = None

    @classmethod
    def of(cls, value: Any, redact: tuple[str, ...] = ()) -> Payload:
        """Copy `value`. `redact` names the object fields to take out, at any depth."""
        try:
            data = copy_json(value)
        except ContractError:
            return cls(PayloadState.NOT_JSON, None)
        removed: list[str] = []
        data = _redact(data, frozenset(redact), "", removed)
        if len(canonical_json(data).encode()) > MAX_INLINE_BYTES:
            return cls(PayloadState.TOO_LARGE, None, tuple(removed), sha256_of(data))
        state = PayloadState.REDACTED if removed else PayloadState.COMPLETE
        return cls(state, data, tuple(removed))

    def validate(self) -> None:
        if self.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON) and self.value is not None:
            raise ContractError("value", f"must be null for {self.state}")
        if (self.sha256 is not None) != (self.state is PayloadState.TOO_LARGE):
            raise ContractError("sha256", "is for too_large, and only for it")
        if self.state is PayloadState.REDACTED and not self.removed:
            raise ContractError("removed", "must say what was redacted")
        if self.state in (PayloadState.COMPLETE, PayloadState.NOT_JSON) and self.removed:
            raise ContractError("removed", f"must be empty for {self.state}")


def _redact(value: Any, names: frozenset[str], where: str, removed: list[str]) -> Any:
    if not names:
        return value
    if isinstance(value, list):
        return [_redact(item, names, f"{where}.{i}", removed) for i, item in enumerate(value)]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        path = f"{where}.{key}"
        if key in names:
            removed.append(path.removeprefix("."))
        else:
            out[key] = _redact(item, names, path, removed)
    return out


@dataclass(frozen=True, slots=True)
class RunStarted(Record):
    context: RunContext
    tools: tuple[ToolDef, ...]
    kind: Literal["run_started"] = "run_started"


class Role(StrEnum):
    USER = "user"
    SYSTEM = "system"
    AGENT = "agent"


@dataclass(frozen=True, slots=True)
class Message(Record):
    """`final` marks the message that the user of the agent received at the end."""

    message_id: str
    role: Role
    content: Payload
    final: bool = False
    kind: Literal["message"] = "message"

    def validate(self) -> None:
        if self.final and self.role is not Role.AGENT:
            raise ContractError("final", "only the agent has a final message")


@dataclass(frozen=True, slots=True)
class ToolCall(Record):
    """A call as the agent made it. `model_call_id` is the id that the model gave it."""

    call_id: str
    tool: ToolName
    tool_version: str
    arguments: Payload
    idempotency_key: str | None = None  # what the agent sent in `key_argument`
    model_call_id: str | None = None
    retry_of: str | None = None  # only when the caller says so. Otherwise it is worked out later
    fallback_for: str | None = None
    kind: Literal["tool_call"] = "tool_call"


class ResultStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    REFUSED = "refused"  # by the Shield. The tool did not run


@dataclass(frozen=True, slots=True)
class ErrorInfo(Record):
    code: FreeText  # blank when an imported record has none, which ToolCert reports
    message: FreeText


@dataclass(frozen=True, slots=True)
class ToolResult(Record):
    """What the agent received. With an injected fault or the Shield, the tool may have done
    something else: `fault_applied` and `shield_decision` say what."""

    call_id: str
    status: ResultStatus
    duration_ms: int
    result: Payload | None = None
    error: ErrorInfo | None = None
    effect_id: str | None = None
    kind: Literal["tool_result"] = "tool_result"

    def validate(self) -> None:
        if (self.status is ResultStatus.OK) != (self.result is not None):
            raise ContractError("result", "is for an ok call, and only for it")
        if (self.status is ResultStatus.OK) == (self.error is not None):
            raise ContractError("error", "is for a call that is not ok, and only for it")


class Decision(StrEnum):
    RUN = "run"  # a new action, or one that is known to have had no effect
    REPLAY = "replay"  # it already happened: return the stored or confirmed result
    REFUSE_CONFLICT = "refuse_conflict"  # the same action with other content
    REFUSE_UNCERTAIN = "refuse_uncertain"  # it may have happened, and nothing can tell
    REFUSE_DONE = "refuse_done"  # it happened, but its result is no longer stored
    UNPROTECTED = "unprotected"  # the write has no identity, so a repeat cannot be recognized
    SHIELD_FAILED = "shield_failed"  # PlotArmor failed. `enforced` says if the write was refused


@dataclass(frozen=True, slots=True)
class ShieldDecision(Record):
    """`enforced` is False when the call went on regardless: in observe mode, or by the setting for
    failures. `ran_as` is the call that made the write which this decision relies on."""

    call_id: str
    decision: Decision
    enforced: bool
    reason: str
    action_key: Sha256 | None = None
    slot: Positive | None = None
    attempt: Positive | None = None
    ran_as: str | None = None
    found_effect_ids: tuple[str, ...] | None = None  # None: no read-back was made
    kind: Literal["shield_decision"] = "shield_decision"

    def validate(self) -> None:
        known = self.decision not in (Decision.UNPROTECTED, Decision.SHIELD_FAILED)
        if known and None in (self.action_key, self.slot):
            raise ContractError("action_key", f"and slot are needed for {self.decision}")


@dataclass(frozen=True, slots=True)
class FaultApplied(Record):
    """Stored before the fault reaches the agent. `executions` is how often the tool has really run
    for this call. `details` says what the fault hid or changed."""

    fault_id: str
    call_id: str
    fault: FaultKind
    executions: int
    phase: FaultPhase = FaultPhase.AFTER_EFFECT
    details: dict[str, Any] = field(default_factory=dict)
    kind: Literal["fault_applied"] = "fault_applied"

    def validate(self) -> None:
        if self.executions < 0:
            raise ContractError("executions", "must be 0 or more")


@dataclass(frozen=True, slots=True)
class ModelUsage(Record):
    """One model turn. A None count or cost is unknown, never zero. `chose` holds the model_call_id
    of each tool call that the turn asked for."""

    usage_id: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cost_microusd: int | None = None  # what the provider reported. A price table fills the rest
    chose: tuple[str, ...] = ()
    kind: Literal["model_usage"] = "model_usage"


@dataclass(frozen=True, slots=True)
class Delegation(Record):
    """This run started another. The child names the parent in its own context."""

    child_run_id: str
    child_agent: str
    call_id: str | None = None  # the tool call that started it
    kind: Literal["delegation"] = "delegation"


@dataclass(frozen=True, slots=True)
class EffectsRead(Record):
    """All effects of `tools` that belong to this run's work, read from the target system itself.

    A write tool that no such event names was not read back, which is not the same as no effects.
    """

    tools: tuple[ToolName, ...]
    effects: tuple[Effect, ...]
    kind: Literal["effects_read"] = "effects_read"

    def validate(self) -> None:
        if any(effect.tool not in self.tools for effect in self.effects):
            raise ContractError("effects", "has an effect of a tool that `tools` does not name")


@dataclass(frozen=True, slots=True)
class EffectsBefore(Record):
    """What the target system held for the things that were requested, read before the first call to
    `tools`. None of it is an effect of this run. It shows that an effect which appears later is new.
    """

    tools: tuple[ToolName, ...]
    effects: tuple[Effect, ...]
    kind: Literal["effects_before"] = "effects_before"

    def validate(self) -> None:
        if any(effect.tool not in self.tools for effect in self.effects):
            raise ContractError("effects", "has an effect of a tool that `tools` does not name")


class RunOutcome(StrEnum):
    """How the run ended, not whether it did what was asked."""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class RunEnded(Record):
    """`lost_events` counts events that could not be stored. If it is not 0, the record is
    incomplete."""

    outcome: RunOutcome
    lost_events: int = 0
    reason: FreeText = ""
    kind: Literal["run_ended"] = "run_ended"


Body = (
    RunStarted | Message | ToolCall | ToolResult | ShieldDecision | FaultApplied | ModelUsage
    | Delegation | EffectsBefore | EffectsRead | RunEnded
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Event(Record):
    """`at_ms` is wall-clock time in milliseconds since 1970. Order comes from `seq` only."""

    org_id: str
    project_id: str
    run_id: str
    seq: Positive
    at_ms: int
    body: Body
    schema_version: Literal["plotarmor.event/v1"] = "plotarmor.event/v1"

    def validate(self) -> None:
        if (self.seq == 1) != isinstance(self.body, RunStarted):
            raise ContractError("body", "run_started is the first event of a run, and only the first")
        if isinstance(self.body, RunStarted):
            c = self.body.context
            if (c.org_id, c.project_id, c.run_id) != (self.org_id, self.project_id, self.run_id):
                raise ContractError("body.context", "must have the scope and run of the event")
