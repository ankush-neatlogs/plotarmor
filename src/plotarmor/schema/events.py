"""The recorded events of a run. Everything PlotArmor reports is computed from them.

A run is an append-only list of events, numbered from 1 without gaps by its one recorder. A tool
call is two events: `tool_call`, stored before the call goes on, and `tool_result`. A call without a
result never ended, and no event is made up for it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from plotarmor.contract import MAX_DEPTH, MAX_RECORDS, NOT_BLANK, ContractError, Effect, added, canonical_json
from plotarmor.schema.base import (
    FreeText,
    Positive,
    Record,
    Sha256,
    ToolName,
    copy_json,
    sha256_of,
)
from plotarmor.schema.faults import FaultKind, FaultPhase, FaultSpec
from plotarmor.schema.run import RunContext
from plotarmor.schema.tool import ToolDef

EVENT_SCHEMA = "plotarmor.event/v1"
MAX_INLINE_BYTES = 256 * 1024


class PayloadState(StrEnum):
    COMPLETE = "complete"
    REDACTED = "redacted"  # fields were taken out on purpose, and nothing else is missing
    PARTIAL = "partial"  # parts could not be stored. `removed` lists these and the redacted ones
    CLIPPED = "clipped"  # it was already cut when PlotArmor received it
    TOO_LARGE = "too_large"  # not stored here. `sha256` identifies the original
    NOT_JSON = "not_json"  # a Python object with no JSON form


@dataclass(frozen=True, slots=True)
class Payload(Record):
    """Data from outside, with an honest note of what is missing. Evidence that needs a missing part
    is `not_assessed`: ask `has` before you use a value.

    `removed` holds the paths that are not there or not whole. Of a list that was cut it holds the
    first item that is missing, such as `rows.1000`, and what follows is missing too. A clipped value
    without `removed` is cut in a place that nobody knows.
    """

    state: PayloadState
    value: Any
    removed: tuple[str, ...] = ()
    sha256: Sha256 | None = None

    @classmethod
    def of(cls, value: Any, redact: tuple[str, ...] = ()) -> Payload:
        """Copy `value`. `redact` names the object fields to take out, at any depth.

        What has no exact JSON form is taken out by itself, such as a number over 2^53 - 1 or an
        object, and a list is cut after 1,000 items. The rest is still evidence.
        """
        parts = _Parts(frozenset(redact))
        try:
            data = parts.copy(value, "", 0)
        except ContractError:
            return cls(PayloadState.NOT_JSON, None)
        removed = tuple(parts.redacted + parts.lost)
        if len(canonical_json(data).encode()) > MAX_INLINE_BYTES:
            return cls(PayloadState.TOO_LARGE, None, removed, sha256_of(data))
        if parts.lost:
            return cls(PayloadState.PARTIAL, data, removed)
        return cls(PayloadState.REDACTED if removed else PayloadState.COMPLETE, data, removed)

    @classmethod
    def clipped(cls, value: Any, removed: tuple[str, ...] = (), redact: tuple[str, ...] = ()) -> Payload:
        """A value that the source had cut. `removed` names the cut fields, if it says which."""
        stored = cls.of(value, redact)
        if stored.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON):
            return stored
        # Without knowing where it was cut, other gaps would look like the only ones.
        return cls(PayloadState.CLIPPED, stored.value, (*removed, *stored.removed) if removed else ())

    def has(self, path: str = "") -> bool:
        """Whether the whole value at this path is here. "" is the payload itself."""
        if self.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON):
            return False
        if self.state is PayloadState.CLIPPED and not self.removed:
            return False
        return not any(_touches(path.split(".") if path else [], gap.split(".")) for gap in self.removed)

    def validate(self) -> None:
        if self.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON) and self.value is not None:
            raise ContractError("value", f"must be null for {self.state}")
        if (self.sha256 is not None) != (self.state is PayloadState.TOO_LARGE):
            raise ContractError("sha256", "is for too_large, and only for it")
        if self.state in (PayloadState.REDACTED, PayloadState.PARTIAL) and not self.removed:
            raise ContractError("removed", "must say what is missing")
        if self.state in (PayloadState.COMPLETE, PayloadState.NOT_JSON) and self.removed:
            raise ContractError("removed", f"must be empty for {self.state}")
        if _longest(self.value) > MAX_RECORDS:
            raise ContractError("value", f"has a list of more than {MAX_RECORDS} items")


def _touches(path: list[str], gap: list[str]) -> bool:
    """The gap is in the value at `path`, or the value is in the gap."""
    for ours, theirs in zip(path, gap, strict=False):
        if ours != theirs:
            # A list is cut from one item on.
            return ours.isdecimal() and theirs == str(MAX_RECORDS) and int(ours) > MAX_RECORDS
    return True


def _longest(value: Any) -> int:
    if isinstance(value, dict):
        return max(map(_longest, value.values()), default=0)
    if isinstance(value, list):
        return max(len(value), *map(_longest, value), 0)
    return 0


class _Endless(ContractError):
    """Too deep, or it contains itself. Looking for more parts could take forever."""


class _Parts:
    """Copies what can be stored, and remembers what cannot."""

    def __init__(self, redact: frozenset[str]) -> None:
        self._redact = redact
        self.redacted: list[str] = []
        self.lost: list[str] = []

    def copy(self, value: Any, path: str, depth: int) -> Any:
        """Raises ContractError if there is nothing to keep, and for data without an end."""
        if depth > MAX_DEPTH:
            raise _Endless(path, f"is nested more than {MAX_DEPTH} levels deep")
        if isinstance(value, dict):
            copy_json(dict.fromkeys(value), path)  # keys that are no text have no path either
            return self._each(value.items(), path, depth, {})
        if isinstance(value, (list, tuple)):
            out = self._each(enumerate(value[:MAX_RECORDS]), path, depth, {})
            if len(value) > MAX_RECORDS:
                self.lost.append(f"{path}{MAX_RECORDS}")
            return [out.get(i) for i in range(min(len(value), MAX_RECORDS))]
        return copy_json(value, path or "value")

    def _each(self, items: Iterable[tuple[Any, Any]], path: str, depth: int, out: dict[Any, Any]) -> Any:
        for key, item in items:
            where = f"{path}{key}"
            if key in self._redact and re.search(NOT_BLANK, where):
                self.redacted.append(where)
                continue
            try:
                out[key] = self.copy(item, f"{where}.", depth + 1)
            except _Endless:
                raise
            except ContractError:
                if not re.search(NOT_BLANK, where):
                    raise
                self.lost.append(where)
        return out


@dataclass(frozen=True, slots=True)
class RunStarted(Record):
    """`tools` are those that were wrapped before the run. `tool_added` adds the others."""

    context: RunContext
    tools: tuple[ToolDef, ...]
    kind: Literal["run_started"] = "run_started"


@dataclass(frozen=True, slots=True)
class ToolAdded(Record):
    """A tool that was wrapped after the run started. It comes before the first call to it. A second
    definition under the same name is another tool, and then no check can use either."""

    tool: ToolDef
    kind: Literal["tool_added"] = "tool_added"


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
    something else: `fault_applied` and `shield_decision` say what. `effect_hidden`: the answer named its
    effect, and the owner keeps the id out of the record."""

    call_id: str
    status: ResultStatus
    duration_ms: int | None  # None: an imported record does not say
    result: Payload | None = None
    error: ErrorInfo | None = None
    effect_id: str | None = None
    kind: Literal["tool_result"] = "tool_result"
    effect_hidden: bool = added(False)

    def validate(self) -> None:
        if self.effect_hidden and self.effect_id is not None:
            raise ContractError("effect_hidden", "is for an answer whose effect_id is not here")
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
    REFUSE_LIMIT = "refuse_limit"
    REFUSE_NOT_REQUESTED = "refuse_not_requested"
    REFUSE_TOOL = "refuse_tool"
    REQUESTS_UNKNOWN = "requests_unknown"
    NOT_NEEDED = "not_needed"  # the tool declares that a repeat has no second effect
    UNPROTECTED = "unprotected"  # the write has no identity, so a repeat cannot be recognized
    SHIELD_FAILED = "shield_failed"  # PlotArmor failed. `enforced` says if the write was refused


@dataclass(frozen=True, slots=True)
class TotalMoved(Record):
    """The number `field` before an attempt and now. One write moves it by `step`. No other write that
    PlotArmor knows of can have moved it in between. It proves less than a record."""

    field: str
    before: float
    after: float
    step: float


@dataclass(frozen=True, slots=True)
class ShieldDecision(Record):
    """`enforced` is False when the call went on regardless: in observe mode, or by the setting for
    failures. `ran_as` is the call that made the write which this decision relies on, and `ran_in_run`
    its run, if that is another one: before a restart, or of a parent or sub-agent.

    `extra_effect_ids` are effects that the read-back found beyond what the permitted writes explain,
    for example because a proxy below the Shield delivered one call twice. Nobody can undo them."""

    call_id: str
    decision: Decision
    enforced: bool
    reason: str
    action_key: Sha256 | None = None
    slot: Positive | None = None
    attempt: Positive | None = None
    ran_as: str | None = None
    found_effect_ids: tuple[str, ...] | None = None  # None: no read-back was made
    ran_in_run: str | None = added(None)
    extra_effect_ids: tuple[str, ...] = added(())
    total: TotalMoved | None = added(None)  # what the decision rests on, if it rests on a total
    refused_by: str | None = added(None)  # requests, tools or limit
    kind: Literal["shield_decision"] = "shield_decision"

    def validate(self) -> None:
        known = self.decision not in (
            Decision.NOT_NEEDED,
            Decision.UNPROTECTED,
            Decision.SHIELD_FAILED,
            Decision.REFUSE_LIMIT,
            Decision.REFUSE_NOT_REQUESTED,
            Decision.REFUSE_TOOL,
            Decision.REQUESTS_UNKNOWN,
        )
        if known and None in (self.action_key, self.slot):
            raise ContractError("action_key", f"and slot are needed for {self.decision}")
        if self.ran_in_run is not None and self.ran_as is None:
            raise ContractError("ran_in_run", "needs ran_as")
        if not set(self.extra_effect_ids) <= set(self.found_effect_ids or ()):
            raise ContractError("extra_effect_ids", "must be among found_effect_ids")
        if self.refused_by is not None and self.refused_by not in ("requests", "tools", "limit"):
            raise ContractError("refused_by", "must be requests, tools or limit")


class BeforeWriteOutcome(StrEnum):
    NOT_ASKED = "not_asked"
    PASSED = "passed"
    MARKED = "marked"
    HELD = "held"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BeforeWriteAnswer(Record):
    question: FreeText
    answer: bool
    probability: float

    def validate(self) -> None:
        if not 0 <= self.probability <= 1:
            raise ContractError("probability", "must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class BeforeWriteDecision(Record):
    call_id: str
    outcome: BeforeWriteOutcome
    enforced: bool
    reason: FreeText
    refused_by: str | None = added(None)
    model: str | None = added(None)
    answers: tuple[BeforeWriteAnswer, ...] = added(())
    duration_ms: int | None = added(None)
    input_sha256: Sha256 | None = added(None)
    usage: dict[str, Any] = field(default_factory=dict, metadata={"added": True})
    cut: bool = added(False)
    kind: Literal["before_write_decision"] = "before_write_decision"


@dataclass(frozen=True, slots=True)
class FaultApplied(Record):
    """Stored before the fault reaches the agent, and only if it does. `executions` is how often the
    tool has really run for this call. docs/faults.md lists what `details` can hold, such as
    `effect_ids`: the effects that the tool reported, also when the agent never saw them."""

    fault_id: str
    call_id: str
    fault: FaultKind
    executions: int
    kind: Literal["fault_applied"] = "fault_applied"
    phase: FaultPhase | None = added(None)
    details: dict[str, Any] = field(default_factory=dict, metadata={"added": True})

    def validate(self) -> None:
        if self.phase is not None and (self.phase is FaultPhase.BEFORE_EFFECT) != (self.executions == 0):
            raise ContractError("phase", "is before_effect if and only if the tool did not run")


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

    `seen` has the number of the last event of each run that was on record before the reading
    began. It covers the calls up to there and no others, whatever the clocks say. None means that nobody
    recorded the snapshot, so cross-run order is unknown.
    """

    tools: tuple[ToolName, ...]
    effects: tuple[Effect, ...]
    kind: Literal["effects_read"] = "effects_read"
    seen: dict[str, Positive] | None = added(None)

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
    incomplete. `unfired_faults` were planned and never happened, so the run did not test them."""

    outcome: RunOutcome
    lost_events: int = 0
    reason: FreeText = ""
    kind: Literal["run_ended"] = "run_ended"
    unfired_faults: tuple[FaultSpec, ...] = added(())


Body = (
    RunStarted | ToolAdded | Message | ToolCall | ToolResult | ShieldDecision | BeforeWriteDecision | FaultApplied
    | ModelUsage | Delegation | EffectsBefore | EffectsRead | RunEnded
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class SourceRef(Record):
    """Where an imported event came from. `position` finds the part in the source, such as a line or
    a span id, and `sha256` is the hash of its bytes there."""

    source: str
    position: str
    sha256: Sha256


@dataclass(frozen=True, slots=True)
class Event(Record):
    """`at_ms` is wall-clock time in milliseconds since 1970, or None if an imported record does not
    say. Zero would look like a real time. Order comes from `seq` only."""

    org_id: str
    project_id: str
    run_id: str
    seq: Positive
    at_ms: int | None
    body: Body
    schema_version: Literal["plotarmor.event/v1"] = "plotarmor.event/v1"
    source_ref: SourceRef | None = added(None)

    def validate(self) -> None:
        untimed = isinstance(self.body, ToolResult) and self.body.duration_ms is None
        if self.source_ref is None and (self.at_ms is None or untimed):
            raise ContractError("source_ref", "is needed when a time is unknown: only imports have that")
        if isinstance(self.body, EffectsRead) and self.body.seen and self.body.seen.get(self.run_id, 0) >= self.seq:
            raise ContractError("body.seen", "names an event of this run that is not before the reading")
        if (self.seq == 1) != isinstance(self.body, RunStarted):
            raise ContractError("body", "run_started is the first event of a run, and only the first")
        if isinstance(self.body, RunStarted):
            c = self.body.context
            if (c.org_id, c.project_id, c.run_id) != (self.org_id, self.project_id, self.run_id):
                raise ContractError("body.context", "must have the scope and run of the event")
