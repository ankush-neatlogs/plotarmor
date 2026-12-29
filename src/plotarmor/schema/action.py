"""An external action, its key, and the stored claim that keeps it from happening twice.

The key is made of the owner's identity fields and the piece of work. The agent's own keys, texts and
other arguments never enter it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from plotarmor.contract import ContractError, added, canonical_json
from plotarmor.schema.base import FreeText, Positive, Record, Sha256, ToolName, copy_json, sha256_of
from plotarmor.schema.events import Payload
from plotarmor.schema.run import RunContext
from plotarmor.schema.tool import ToolDef

ACTION_SCHEMA = "plotarmor.action/v1"
TARGET_SCHEMA = "plotarmor.target/v1"
NEVER_MS = 2**52  # as a time it is over 100,000 years away. See `Attempt`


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

    def fits_answer(self, answer: Any) -> bool:
        """Whether each identity field that the answer of a tool has is clearly that of this action. If not,
        the answer proves nothing about it. A field that is null or not there says nothing. Only the fields
        of the answer itself count, and not what is inside them."""
        if not isinstance(answer, Mapping):
            return True
        try:
            shown = {name: answer.get(name) for name in self.identity}
            return all(value is None or clearly_same(value, self.identity[name]) for name, value in shown.items())
        except Exception:  # noqa: BLE001 - it is the tool's own object, and nobody could look at all of it
            return False

    def validate(self) -> None:
        if not self.identity or any(value is None for value in self.identity.values()):
            raise ContractError("identity", "needs at least one field, and none may be null")

    @classmethod
    def of(cls, context: RunContext, tool: ToolDef, arguments: dict[str, Any]) -> ExternalAction:
        """Raises NoIdentity if the tool or the call does not say which thing is acted on."""
        return cls._of_values(context, tool, arguments, tool.item_identity_fields, tool.item_content_fields)

    @classmethod
    def items_of(cls, context: RunContext, tool: ToolDef, arguments: Mapping[str, Any]) -> tuple[ExternalAction, ...]:
        if tool.batch is None:
            return (cls.of(context, tool, dict(arguments)),)
        items = arguments.get(tool.batch.items_field)
        if not isinstance(items, list) or any(not isinstance(item, Mapping) for item in items):
            raise NoIdentity(f"the call to {tool.name} has no list of item objects")
        return tuple(cls.item_of(context, tool, item, items) for item in items)

    @classmethod
    def item_of(
        cls,
        context: RunContext,
        tool: ToolDef,
        item: Mapping[str, Any],
        all_items: Sequence[Mapping[str, Any]] = (),
    ) -> ExternalAction:
        """Build the action for one item of a declared batch."""
        if tool.batch is None:
            raise NoIdentity(f"{tool.name} declares no batch")
        identity_fields, content_fields = tool.item_identity_fields, tool.item_content_fields
        current = list(all_items) or [item]
        identity = cls._values(item, identity_fields, tool.name)
        content = {name: normal(item.get(name)) for name in content_fields}
        requests = context.requests or ()
        allowed = sum(
            request.count * sum(
                _matches(candidate, identity, content={})
                for candidate in _request_items(request, tool.batch.items_field)
            )
            for request in requests
            if request.tool == tool.name
        )
        same = sum(
            request.count * sum(
                _matches(candidate, identity, content)
                for candidate in _request_items(request, tool.batch.items_field)
            )
            for request in requests
            if request.tool == tool.name
        )
        if not requests or not allowed:
            allowed = sum(_matches(candidate, identity, content={}) for candidate in current) or 1
            same = sum(_matches(candidate, identity, content) for candidate in current) or 1
        return cls(
            context.org_id, context.project_id, context.work_id, tool.name, identity, content,
            max(allowed, 1), max(same, 1),
        )

    @classmethod
    def _of_values(
        cls,
        context: RunContext,
        tool: ToolDef,
        arguments: Mapping[str, Any],
        identity_fields: Sequence[str],
        content_fields: Sequence[str],
    ) -> ExternalAction:
        if not identity_fields:
            raise NoIdentity(f"{tool.name} declares no identity fields")
        lacks = [name for name in identity_fields if arguments.get(name) is None]
        if lacks:
            raise NoIdentity(f"the call to {tool.name} has no {', '.join(lacks)}")
        identity = cls._values(arguments, identity_fields, tool.name)
        content = {name: normal(arguments.get(name)) for name in content_fields}
        requests = [
            request
            for request in context.requests or ()
            if request.tool == tool.name
            and all(_equal(request.fields.get(name), value) for name, value in identity.items())
        ]
        same = [
            request
            for request in requests
            if all(_equal(request.fields.get(name, value), value) for name, value in content.items())
        ]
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

    @staticmethod
    def _values(values: Mapping[str, Any], fields: Sequence[str], tool: str) -> dict[str, Any]:
        lacks = [name for name in fields if values.get(name) is None]
        if lacks:
            raise NoIdentity(f"the call to {tool} has no {', '.join(lacks)}")
        try:
            return {name: normal(values[name]) for name in fields}
        except ContractError as exc:
            raise NoIdentity(f"an identity or content field of {tool} is not JSON") from exc


def _request_items(request: Any, field: str) -> tuple[Mapping[str, Any], ...]:
    value = request.fields.get(field)
    return tuple(item for item in value or () if isinstance(item, Mapping)) if isinstance(value, list) else ()


def _matches(
    item: Mapping[str, Any], identity: Mapping[str, Any], content: Mapping[str, Any] | None = None
) -> bool:
    return all(_equal(item.get(name), value) for name, value in identity.items()) and all(
        _equal(item.get(name, value), value) for name, value in (content or {}).items()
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


def _equal(value: Any, known: Any) -> bool:
    """`known` is in its normal form. For Python 1 equals true, and for JSON it does not."""
    return canonical_json(normal(value)) == canonical_json(known)


def clearly_same(value: Any, known: Any) -> bool:
    """Whether a value in the answer of a tool is for sure the one of the call, which is `known` in its
    normal form. A system may answer 20 or "20.00" for "20". Whatever nobody but the owner can tell, such as
    another case, a day with a time or a list in another order, is not clear, and so is a value without a
    JSON form."""
    try:
        if _equal(value, known):
            return True
        shown, asked = _decimal(normal(value)), _decimal(known)
    except (ContractError, RecursionError):
        return False
    return shown is not None and shown == asked


# "007" and "12E3" are ids that look like numbers, and so is "+49": they are not 7, 12000 and 49.
_PLAIN = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")


def _decimal(value: Any) -> Decimal | None:
    """A number, or a text that is nothing but a plain decimal."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Decimal(repr(value))
    return Decimal(value) if isinstance(value, str) and _PLAIN.fullmatch(value) else None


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

    If the tool answered with success, but about another thing, the write did happen, and nobody knows
    where. A read-back that does not find it then says nothing, however late. So that time never comes, and
    NEVER_MS is added to it. `over_at_ms` still says when nobody is working on the write any more.

    In a record both times are by the clock of the store. They are for comparing, not for showing.
    """

    run_id: str
    call_id: str
    at_ms: int
    settles_at_ms: int
    known_effect_ids: tuple[str, ...] | None = None
    total: TotalRead | None = added(None)
    read_at_ms: int | None = added(None)

    @property
    def never_settles(self) -> bool:
        return self.settles_at_ms >= NEVER_MS

    @property
    def over_at_ms(self) -> int:
        return self.settles_at_ms - NEVER_MS if self.never_settles else self.settles_at_ms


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

    def validate(self) -> None:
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
