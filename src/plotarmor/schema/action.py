"""An external action, its key, and the stored claim that keeps it from happening twice.

The key is made of the owner's identity fields and the piece of work. The agent's own keys, texts and
other arguments never enter it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Literal

from plotarmor.contract import ContractError, added, canonical_json
from plotarmor.schema.base import FreeText, Positive, Record, Sha256, ToolName, copy_json, sha256_of
from plotarmor.schema.events import Payload
from plotarmor.schema.run import RunContext
from plotarmor.schema.tool import ToolDef

ACTION_SCHEMA = "plotarmor.action/v1"
TARGET_SCHEMA = "plotarmor.target/v1"


class NoIdentity(Exception):
    """The write cannot be recognized if it is repeated. The message says why."""


@dataclass(frozen=True, slots=True)
class ExternalAction(Record):
    """A write that the agent wants to make.

    `allowed` is how often the work may make it, and `allowed_same` how often with this very content. It
    is 0 when the requests ask for other content only. The first write of anything goes through all the
    same: the Shield stops repeats, and the referee judges what was asked for.
    """

    org_id: str
    project_id: str
    work_id: str
    tool: ToolName
    identity: dict[str, Any]
    content: dict[str, Any]
    allowed: Positive = 1
    allowed_same: int = added(1)
    schema_version: Literal["plotarmor.action/v1"] = "plotarmor.action/v1"

    @property
    def key(self) -> str:
        return sha256_of(
            [ACTION_SCHEMA, self.org_id, self.project_id, self.work_id, self.tool, self.identity]
        )

    @property
    def target_key(self) -> str:
        """The thing that is acted on, whatever the piece of work. A read-back finds the effects of
        every action with this key."""
        return sha256_of([TARGET_SCHEMA, self.org_id, self.project_id, self.tool, self.identity])

    @property
    def content_sha256(self) -> str:
        return sha256_of(self.content)

    def validate(self) -> None:
        if not self.identity or any(value is None for value in self.identity.values()):
            raise ContractError("identity", "needs at least one field, and none may be null")

    @classmethod
    def of(cls, context: RunContext, tool: ToolDef, arguments: dict[str, Any]) -> ExternalAction:
        """Raises NoIdentity if the tool or the call does not say which thing is acted on."""
        if not tool.identity_fields:
            raise NoIdentity(f"{tool.name} declares no identity fields")
        lacks = [name for name in tool.identity_fields if arguments.get(name) is None]
        if lacks:
            raise NoIdentity(f"the call to {tool.name} has no {', '.join(lacks)}")
        try:
            identity = {name: normal(arguments[name]) for name in tool.identity_fields}
            content = {name: normal(arguments.get(name)) for name in tool.content_fields}
        except ContractError as exc:
            raise NoIdentity(f"an identity or content field of {tool.name} is not JSON") from exc
        requests = [
            request
            for request in context.requests or ()
            if request.tool == tool.name
            and all(canonical_json(normal(request.fields.get(name))) == canonical_json(value) for name, value in identity.items())
        ]
        same = [
            request
            for request in requests
            if all(canonical_json(normal(request.fields.get(name, value))) == canonical_json(value) for name, value in content.items())
        ]
        # Without a request record, one is all that can be justified.
        return cls(
            context.org_id,
            context.project_id,
            context.work_id,
            tool.name,
            identity,
            content,
            max(sum(request.count for request in requests), 1),
            sum(request.count for request in same) if requests else 1,
        )


def normal(value: Any) -> Any:
    """One form for values that a repeated call may write differently: 50 and 50.0, or spaces."""
    value = copy_json(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value).strip()
    if isinstance(value, list):
        return [normal(item) for item in value]
    if isinstance(value, dict):
        return {key: normal(item) for key, item in value.items()}
    return value


def same_identity_value(expected: Any, answered: Any) -> bool | None:
    """Return true for the same identity value, or None when an answer is unclear."""
    if answered is None:
        return None
    try:
        return _same_identity(normal(expected), normal(answered))
    except ContractError:
        return None


def _same_identity(expected: Any, answered: Any) -> bool:
    if isinstance(expected, bool) or isinstance(answered, bool):
        return isinstance(expected, bool) and isinstance(answered, bool) and expected == answered
    if isinstance(expected, (int, float, Decimal)) or isinstance(answered, (int, float, Decimal)):
        return _same_number(expected, answered)
    if isinstance(expected, str) or isinstance(answered, str):
        if isinstance(expected, str) and isinstance(answered, str) and expected == answered:
            return True
        return _same_number_text(expected, answered)
    if isinstance(expected, list) or isinstance(answered, list):
        return (
            isinstance(expected, list)
            and isinstance(answered, list)
            and len(expected) == len(answered)
            and all(_same_identity(left, right) for left, right in zip(expected, answered, strict=True))
        )
    if isinstance(expected, dict) or isinstance(answered, dict):
        return (
            isinstance(expected, dict)
            and isinstance(answered, dict)
            and expected.keys() == answered.keys()
            and all(_same_identity(expected[key], answered[key]) for key in expected)
        )
    return type(expected) is type(answered) and expected == answered


def _same_number(expected: Any, answered: Any) -> bool:
    if isinstance(expected, str) or isinstance(answered, str):
        return _same_number_text(expected, answered)
    return (
        isinstance(expected, (int, float, Decimal))
        and not isinstance(expected, bool)
        and isinstance(answered, (int, float, Decimal))
        and not isinstance(answered, bool)
        and expected == answered
    )


def _same_number_text(expected: Any, answered: Any) -> bool:
    if not isinstance(expected, (str, int, float, Decimal)) or isinstance(expected, bool):
        return False
    if not isinstance(answered, (str, int, float, Decimal)) or isinstance(answered, bool):
        return False
    left_text, right_text = str(expected), str(answered)
    plain = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?"
    if re.fullmatch(plain, left_text) is None or re.fullmatch(plain, right_text) is None:
        return False
    try:
        left, right = Decimal(left_text), Decimal(right_text)
    except (InvalidOperation, ValueError):
        return False
    return left == right



class ActionState(StrEnum):
    CLAIMED = "claimed"  # stored before the write. After `settles_at_ms` nobody is working on it any more
    UNCERTAIN = "uncertain"  # the call ended without saying whether the write happened
    ACCEPTED = "accepted"  # the tool has started a job, and nobody knows yet how that ended
    DONE = "done"
    FAILED = "failed"  # known to have had no effect, so it may run again


class ConfirmedBy(StrEnum):
    RESPONSE = "response"
    READ_BACK = "read_back"
    PERSON = "person"  # `ActionRecord.settlements` says who
    JOB = "job"  # the status of the job that the tool has started
    TOTAL = "total"  # a number moved by exactly one write. Weaker than a record: it does not say whose


class UncertainReason(StrEnum):
    ANSWER_IDENTITY = "answer_identity"


@dataclass(frozen=True, slots=True)
class TotalRead(Record):
    """The number that `ToolDef.total` names, read before an attempt, and how far the write moves it.

    `key` is the hash of which number it is. It is blank, and `value` is None, if it could not be read:
    then nobody knows which number this write moves. `at_ms` is the time of the store just before the
    reading started: the caller takes it from `ActionStore.now_ms`, so no store moves it to another clock.
    `settle_ms` is that of the tool: this reading can be so far behind, and the write takes so long to show.
    """

    key: FreeText
    value: float | None
    step: float | None
    at_ms: int
    settle_ms: int

    def validate(self) -> None:
        if (self.value is None) != (self.key == ""):
            raise ContractError("value", "goes together with key")


@dataclass(frozen=True, slots=True)
class Attempt(Record):
    """One try to make the write.

    `known_effect_ids` holds the effects with this identity that were there before it, or None if
    they could not be read. Without them, an old effect could be taken for this one. For a read-back
    the caller supplies `read_at_ms` on the store clock. The store uses it for `at_ms` instead of shifting
    the caller's time: a claim can arrive late and the caller can die before starting the write.
    `settles_at_ms`: from then on, an effect
    that cannot be found did not happen. The write must start early enough for that to be true.

    In a record both times are by the clock of the store. They are for comparing, not for showing.
    """

    run_id: str
    call_id: str
    at_ms: int
    settles_at_ms: int
    known_effect_ids: tuple[str, ...] | None = None
    total: TotalRead | None = added(None)
    read_at_ms: int | None = added(None)


@dataclass(frozen=True, slots=True)
class Settlement(Record):
    """What a person found out about a write that nothing else could tell about. `at_ms` is the time of
    day in milliseconds since 1970."""

    person: str
    reason: str
    happened: bool
    at_ms: int


@dataclass(frozen=True, slots=True)
class AcceptedJob(Record):
    """`answer` is what the tool said when it accepted the job. A repeat gets it again while the job runs.
    The store sets `shared` if another slot of this tool in this project has the same id. Then the status
    cannot identify either job, even after the other slot starts a new attempt."""

    job_id: str
    answer: Payload
    shared: bool = added(False)


@dataclass(frozen=True, slots=True)
class ActionRecord(Record):
    """The stored state of one permitted write. An action that may happen n times has n slots.

    `extra_effect_ids` are effects that a read-back found beyond what the slots can explain, for example
    because a proxy below the Shield delivered one call twice. The Shield cannot undo them.
    `settlements` are the decisions of people about this slot, the oldest first. They stay when the slot
    is used again.
    """

    org_id: str
    project_id: str
    action_key: Sha256
    slot: Positive
    attempt_number: Positive
    state: ActionState
    tool: ToolName
    content_sha256: Sha256
    attempt: Attempt
    effect_id: str | None = None
    result: Payload | None = None
    confirmed_by: ConfirmedBy | None = None
    finished_at_ms: int | None = None
    extra_effect_ids: tuple[str, ...] = added(())
    settlements: tuple[Settlement, ...] = added(())
    job: AcceptedJob | None = added(None)
    uncertain_reason: UncertainReason | None = added(None)

    def validate(self) -> None:
        if self.state is not ActionState.UNCERTAIN and self.uncertain_reason is not None:
            raise ContractError("uncertain_reason", "is only for an uncertain action")
        if self.state is ActionState.ACCEPTED and self.job is None:
            raise ContractError("job", "is needed for an accepted action")
        if (self.state is ActionState.DONE) != (self.confirmed_by is not None):
            raise ContractError("confirmed_by", "is for a done action, and only for it")
        if (self.state is ActionState.CLAIMED) != (self.finished_at_ms is None):
            raise ContractError("finished_at_ms", "is missing only while the action is claimed")
        if self.state is not ActionState.DONE and (self.result or self.effect_id or self.extra_effect_ids):
            raise ContractError("result", "and effect ids are for a done action only")


class ClaimOutcome(StrEnum):
    """What the store answers. The first row that applies wins; see docs/architecture.md."""

    RUN = "run"  # the claim is stored: make the write
    RESOLVE = "resolve"  # an earlier attempt may have happened: find out first
    WAIT = "wait"  # another call is making this write now
    REPLAY = "replay"  # it is done
    CONFLICT = "conflict"  # every permitted write is used, by other content


@dataclass(frozen=True, slots=True)
class Claim(Record):
    """`record` is the slot that the outcome is about, and `now_ms` the time of the store.

    `others` is empty for RUN, and else every other slot with the same `target_key`, also those of other
    pieces of work. A read-back finds the effects of all of them, and needs to know whose it found. If the
    attempt of `record` has a total, `others` also has every slot that can have moved it since: those with
    the same `total.key` or a blank one, and those of the same tool without a total, if their settle time
    is `total.at_ms - total.settle_ms` or later.
    """

    outcome: ClaimOutcome
    record: ActionRecord
    now_ms: int
    others: tuple[ActionRecord, ...] = ()
