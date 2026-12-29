"""What the owner declares about a tool: its schemas, its side effect and how a write is recognized."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from plotarmor.contract import TOOL_CHECKS, ContractError, added
from plotarmor.schema.base import FreeText, Positive, Record, ToolName


class SideEffectKind(StrEnum):
    READ = "read"
    WRITE = "write"  # can be undone with another call
    DESTRUCTIVE = "destructive"  # deletes or overwrites data
    IRREVERSIBLE = "irreversible"  # leaves the system: a payment, an email
    UNKNOWN = "unknown"  # nobody declared it. It is never treated as a read


class Idempotency(StrEnum):
    """What the target system itself does with a repeated call."""

    NONE = "none"  # a repeat has a second effect
    KEY = "key"  # a repeat with the same `key_argument` has no second effect
    NATURAL = "natural"  # a repeat with the same arguments has no second effect
    UNKNOWN = "unknown"


class ErrorMeaning(StrEnum):
    NO_EFFECT = "no_effect"  # the tool guarantees that nothing was written
    UNKNOWN = "unknown"


class OnFailure(StrEnum):
    """What guard mode does with a write when PlotArmor itself fails before the write."""

    REFUSE = "refuse"
    ALLOW = "allow"


@dataclass(frozen=True, slots=True)
class RecordStatus(Record):
    """The status field of a record and the values that settle its write."""

    field: str
    done: tuple[FreeText, ...]
    failed: tuple[FreeText, ...]

    def validate(self) -> None:
        values = (*self.done, *self.failed)
        if not values:
            raise ContractError("done", "or failed must name a value")
        if len(set(values)) != len(values):
            raise ContractError("failed", "done and failed must not repeat a value")


@dataclass(frozen=True, slots=True)
class ReadBack(Record):
    """The tool has a function that lists the effects with a given identity.

    `settle_ms` is how long after the end of a write its effect may still be invisible to that
    function. "Not found" means nothing before that time has passed.
    """

    settle_ms: int


class OtherWriters(StrEnum):
    """Who else moves a total while it is not known whether a write of ours has moved it."""

    NONE = "none"  # nobody
    ACCEPTED = "accepted"  # somebody may, and the owner accepts what docs/shield.md says about that


@dataclass(frozen=True, slots=True)
class Total(Record):
    """The target system shows no record of a write, only a number that the write moves, such as a balance
    or a count. The Shield reads it before the write, and compares when it is not known what happened.

    This is weaker than `read_back`: a number does not say who moved it. `field` is its name, such as
    `balance`. One write moves it by `step`, or by `step` times the argument `step_field`: a refund of 40
    with `step=-1` and `step_field="amount"` takes 40 off. `settle_ms` is how long after the end of a
    write the number may still be the old one. With `other_writers="none"` you promise that nobody whom
    PlotArmor does not know moves the number from `settle_ms` before our first reading until the matter is
    decided. Numbers are compared exactly, so a system that counts money in binary fractions must be read in
    its smallest unit, as a whole number.
    """

    field: str
    settle_ms: int
    other_writers: OtherWriters
    step: float = 1.0
    step_field: str | None = None

    def validate(self) -> None:
        if self.step == 0:
            raise ContractError("step", "must not be 0: then the number says nothing")


@dataclass(frozen=True, slots=True)
class Job(Record):
    """The tool only accepts a job, and the write happens later.

    `id_field` is the field of the answer that holds the id of the job. `timeout_ms` is the longest time
    that a job can still be at work after it was accepted. When nobody can tell what became of a job, a
    repeated call waits until that time has passed, but for `wait_ms` at most: if it would take longer, the
    call is refused and says when to come back. None waits as long as it takes.
    """

    id_field: str
    timeout_ms: Positive
    wait_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Pagination(Record):
    cursor_argument: str
    next_cursor_field: str
    items_field: str


@dataclass(frozen=True, slots=True)
class ToolDef(Record):
    """Set by the owner before the run.

    `identity_fields` are the arguments that say which thing the write acts on, such as the order.
    `content_fields` are the arguments that must not change in a repeat, such as the amount. `worded_by_agent`
    names string arguments whose words the agent may choose when a request is matched. All other arguments,
    such as a note or a key that the agent made up, are ignored when PlotArmor decides whether two calls are
    the same write. All are top-level arguments.

    `timeout_ms` is the longest time that a call can still be working. The Shield relies on it.
    """

    name: ToolName
    version: str
    input_schema: dict[str, Any]
    side_effect: SideEffectKind
    output_schema: dict[str, Any] | None = None
    timeout_ms: Positive | None = None
    permissions: tuple[str, ...] = ()
    identity_fields: tuple[str, ...] = ()
    content_fields: tuple[str, ...] = ()
    worded_by_agent: tuple[str, ...] = added(())
    idempotency: Idempotency = Idempotency.UNKNOWN
    key_argument: str | None = None
    effect_id_field: str | None = None  # the field of the result that holds the id of the new record
    status: RecordStatus | None = added(None)  # how a record status settles the write
    read_back: ReadBack | None = None
    errors: dict[str, ErrorMeaning] = field(default_factory=dict)  # error code -> meaning
    on_shield_failure: OnFailure = OnFailure.REFUSE
    pagination: Pagination | None = None
    redact: tuple[str, ...] = ()  # argument and result fields that are never stored in events
    not_applicable: dict[str, str] = field(default_factory=dict)  # ToolCert check -> reason
    total: Total | None = added(None)
    job: Job | None = added(None)

    @property
    def writes(self) -> bool:
        return self.side_effect is not SideEffectKind.READ

    @property
    def protected(self) -> bool:
        """Whether the Shield can recognize a repeat of this write."""
        return self.writes and bool(self.identity_fields)

    def validate(self) -> None:
        if self.input_schema.get("type") != "object":
            raise ContractError("input_schema.type", "must be 'object'")
        properties = self.input_schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ContractError("input_schema.properties", "must be an object")
        named = (*self.identity_fields, *self.content_fields)
        if self.status is not None and self.output_schema is not None:
            output_properties = self.output_schema.get("properties")
            if not isinstance(output_properties, dict) or self.status.field not in output_properties:
                raise ContractError(
                    "status.field", f"output_schema.properties does not define {self.status.field!r}"
                )
        if len(set(named)) != len(named):
            raise ContractError("content_fields", "a field may appear once in identity and content")
        for name in (*named, *filter(None, [self.key_argument])):
            if name not in properties:
                raise ContractError("input_schema.properties", f"does not define {name!r}")
        for name in self.worded_by_agent:
            if name not in properties:
                raise ContractError("worded_by_agent", f"does not define {name!r}")
            if name in self.identity_fields and len(self.identity_fields) == 1:
                raise ContractError(
                    "worded_by_agent",
                    f"must leave an identity field exact; {name!r} is the only identity field",
                )
            schema = properties[name]
            if not isinstance(schema, dict) or schema.get("type") != "string":
                raise ContractError(
                    "worded_by_agent", f"field {name!r} must have a string schema; use a string field"
                )
        if len(set(self.worded_by_agent)) != len(self.worded_by_agent):
            raise ContractError("worded_by_agent", "a field may appear once")
        if self.identity_fields and set(self.identity_fields) <= set(self.worded_by_agent):
            raise ContractError("worded_by_agent", "must leave at least one identity field exact")
        if (self.key_argument is not None) != (self.idempotency is Idempotency.KEY):
            raise ContractError("key_argument", "is needed for idempotency 'key', and only then")
        if self.key_argument in named:
            raise ContractError("key_argument", "cannot identify an action: the agent makes it up")
        if self.content_fields and not self.identity_fields:
            raise ContractError("content_fields", "needs identity_fields")
        if self.identity_fields and not self.writes:
            raise ContractError("identity_fields", "a read has no action to identify")
        if self.identity_fields and self.timeout_ms is None:
            raise ContractError("timeout_ms", "is needed to protect a write")
        if self.read_back is not None and not self.identity_fields:
            raise ContractError("read_back", "needs identity_fields")
        if self.job is not None and not self.identity_fields:
            raise ContractError("job", "needs identity_fields")
        if self.total is not None:
            if not self.identity_fields or self.read_back is not None:
                raise ContractError("total", "needs identity_fields, and no read_back: records prove more")
            if self.total.step_field is not None and self.total.step_field not in named:
                raise ContractError("total.step_field", "must be an identity or a content field")
        for name in self.not_applicable:
            if name not in TOOL_CHECKS:
                raise ContractError("not_applicable", f"unknown check {name!r}")
        if self.writes and "idempotency" in self.not_applicable:
            raise ContractError("not_applicable", "idempotency always applies to a write")
