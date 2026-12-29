"""What the owner declares about a tool: its schemas, its side effect and how a write is recognized."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from plotarmor.contract import TOOL_CHECKS, ContractError, added
from plotarmor.schema.base import Positive, Record, ToolName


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
class Batch(Record):
    """The per-item contract of a tool that accepts several writes at once."""

    items_field: str
    identity_fields: tuple[str, ...]
    content_fields: tuple[str, ...]
    results_field: str
    result_by: Literal["position", "identity"]
    status_field: str
    done: tuple[str, ...]
    not_done: tuple[str, ...]

    def validate(self) -> None:
        fields = (*self.identity_fields, *self.content_fields)
        if not self.items_field.strip() or not self.results_field.strip() or not self.status_field.strip():
            raise ContractError("batch", "field names must not be blank")
        if not self.identity_fields:
            raise ContractError("batch.identity_fields", "needs at least one field")
        if len(set(fields)) != len(fields):
            raise ContractError("batch.content_fields", "a field may appear once in identity and content")
        if self.result_by not in ("position", "identity"):
            raise ContractError("batch.result_by", "must be 'position' or 'identity'")
        done = {word.strip().casefold() for word in self.done}
        not_done = {word.strip().casefold() for word in self.not_done}
        if not done or not not_done or done & not_done:
            raise ContractError("batch.done", "needs done words, and not_done words must be separate")


@dataclass(frozen=True, slots=True)
class ToolDef(Record):
    """Set by the owner before the run.

    `identity_fields` are the arguments that say which thing the write acts on, such as the order.
    `content_fields` are the arguments that must not change in a repeat, such as the amount. All
    other arguments, such as a note or a key that the agent made up, are ignored when PlotArmor
    decides whether two calls are the same write. All are top-level arguments.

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
    idempotency: Idempotency = Idempotency.UNKNOWN
    key_argument: str | None = None
    effect_id_field: str | None = None  # the field of the result that holds the id of the new record
    read_back: ReadBack | None = None
    errors: dict[str, ErrorMeaning] = field(default_factory=dict)  # error code -> meaning
    on_shield_failure: OnFailure = OnFailure.REFUSE
    pagination: Pagination | None = None
    redact: tuple[str, ...] = ()  # argument and result fields that are never stored in events
    not_applicable: dict[str, str] = field(default_factory=dict)  # ToolCert check -> reason
    total: Total | None = added(None)
    job: Job | None = added(None)
    batch: Batch | None = added(None)

    @property
    def item_identity_fields(self) -> tuple[str, ...]:
        return self.batch.identity_fields if self.batch is not None else self.identity_fields

    @property
    def item_content_fields(self) -> tuple[str, ...]:
        return self.batch.content_fields if self.batch is not None else self.content_fields

    @property
    def writes(self) -> bool:
        return self.side_effect is not SideEffectKind.READ

    @property
    def protected(self) -> bool:
        """Whether the Shield can recognize a repeat of this write."""
        return self.writes and bool(self.item_identity_fields)

    def validate(self) -> None:
        if self.input_schema.get("type") != "object":
            raise ContractError("input_schema.type", "must be 'object'")
        properties = self.input_schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ContractError("input_schema.properties", "must be an object")
        if self.batch is None:
            named = (*self.identity_fields, *self.content_fields)
            if len(set(named)) != len(named):
                raise ContractError("content_fields", "a field may appear once in identity and content")
            for name in (*named, *filter(None, [self.key_argument])):
                if name not in properties:
                    raise ContractError("input_schema.properties", f"does not define {name!r}")
        else:
            if self.identity_fields or self.content_fields:
                raise ContractError("batch", "replaces top-level identity_fields and content_fields")
            if self.batch.items_field not in properties:
                raise ContractError("batch.items_field", "is not an input field")
            item_schema = properties[self.batch.items_field]
            item_schema = item_schema if isinstance(item_schema, dict) else {}
            if item_schema.get("type") != "array" or not isinstance(item_schema.get("items"), dict):
                raise ContractError("batch.items_field", "must be an array of item objects")
            item_properties = item_schema["items"].get("properties", {})
            if not isinstance(item_properties, dict):
                raise ContractError("batch.items_field", "items must define object properties")
            for name in (*self.batch.identity_fields, *self.batch.content_fields):
                if name not in item_properties:
                    raise ContractError("batch", f"item properties do not define {name!r}")
            if self.key_argument is not None and self.key_argument not in properties:
                raise ContractError("input_schema.properties", f"does not define {self.key_argument!r}")
            if self.output_schema is not None:
                output_properties = self.output_schema.get("properties", {})
                if self.batch.results_field not in output_properties:
                    raise ContractError("batch.results_field", "is not an output field")
        named = (*self.item_identity_fields, *self.item_content_fields)
        if (self.key_argument is not None) != (self.idempotency is Idempotency.KEY):
            raise ContractError("key_argument", "is needed for idempotency 'key', and only then")
        if self.key_argument in named:
            raise ContractError("key_argument", "cannot identify an action: the agent makes it up")
        if self.item_content_fields and not self.item_identity_fields:
            raise ContractError("content_fields", "needs identity_fields")
        if self.item_identity_fields and not self.writes:
            raise ContractError("identity_fields", "a read has no action to identify")
        if self.item_identity_fields and self.timeout_ms is None:
            raise ContractError("timeout_ms", "is needed to protect a write")
        if self.read_back is not None and not self.item_identity_fields:
            raise ContractError("read_back", "needs identity_fields")
        if self.job is not None and not self.item_identity_fields:
            raise ContractError("job", "needs identity_fields")
        if self.total is not None:
            if not self.item_identity_fields or self.read_back is not None:
                raise ContractError("total", "needs identity_fields, and no read_back: records prove more")
            if self.total.step_field is not None and self.total.step_field not in named:
                raise ContractError("total.step_field", "must be an identity or a content field")
        for name in self.not_applicable:
            if name not in TOOL_CHECKS:
                raise ContractError("not_applicable", f"unknown check {name!r}")
        if self.writes and "idempotency" in self.not_applicable:
            raise ContractError("not_applicable", "idempotency always applies to a write")
