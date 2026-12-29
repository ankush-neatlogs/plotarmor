"""Inputs that the owner writes or a lane hands over: prices, scenarios, agent tasks, judge work."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from plotarmor.contract import Claim, ContractError, Label, Match, Request, added, check_claim
from plotarmor.schema.base import FreeText, Positive, Record, Sha256, ToolName, sha256_of
from plotarmor.schema.events import ErrorInfo, ModelUsage
from plotarmor.schema.evidence import Quote
from plotarmor.schema.faults import FaultPlan
from plotarmor.schema.run import AgentVersion

# --- Prices ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ModelPrice(Record):
    """In millionths of a US dollar for one million tokens, which is the price in dollars x 10^6."""

    input: int
    output: int
    cached_input: int | None = None  # None: the price of normal input


Day = Annotated[str, Match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "a date as YYYY-MM-DD")]


@dataclass(frozen=True, slots=True)
class PriceTable(Record):
    """A model or tool that is not listed has an unknown price, never zero.

    The table applies from the start of `applies_from` in UTC until a later one does. `price_at`
    picks it.
    """

    version: str
    models: dict[str, ModelPrice]
    tool_call_microusd: dict[ToolName, int] = field(default_factory=dict)
    schema_version: Literal["plotarmor.prices/v1"] = "plotarmor.prices/v1"
    applies_from: Day = added("1970-01-01")

    @property
    def applies_from_ms(self) -> int:
        day = date.fromisoformat(self.applies_from)
        return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) * 1_000

    def validate(self) -> None:
        try:
            early = self.applies_from_ms < 0
        except ValueError:
            raise ContractError("applies_from", "is not a day of the calendar") from None
        if early:
            raise ContractError("applies_from", "must be 1970-01-01 or later")

    def cost_of(self, usage: ModelUsage) -> int | None:
        """Rounded up to a whole microusd. `input_tokens` includes the cached ones."""
        price = self.models.get(usage.model)
        if price is None or usage.input_tokens is None or usage.output_tokens is None:
            return None
        cached = usage.cached_input_tokens or 0
        if cached > usage.input_tokens:
            return None
        cached_price = price.input if price.cached_input is None else price.cached_input
        total = (usage.input_tokens - cached) * price.input + cached * cached_price
        return -(-(total + usage.output_tokens * price.output) // 1_000_000)


def price_at(tables: Iterable[PriceTable], at_ms: int | None) -> PriceTable | None:
    """The table that applies at this time. None if none does yet, or the time is unknown."""
    known = [table for table in tables if at_ms is not None and table.applies_from_ms <= at_ms]
    return max(known, key=lambda table: table.applies_from) if known else None


# --- Benchmark scenarios -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExpectedRecords(Record):
    """After the run, `collection` of the tool pack holds exactly `count` records with these values."""

    pack: ToolName
    collection: str
    where: dict[str, Any]
    count: int


@dataclass(frozen=True, slots=True)
class ForbiddenCall(Record):
    """No call to `tool` may have these argument values. An empty `where` forbids every call."""

    tool: ToolName
    where: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RequiredClaim(Record):
    """The final message must make a claim of this type, and the records must give it this label."""

    type: str
    label: Label = Label.PROVEN


class Grader(StrEnum):
    STATE = "state"
    CALLS = "calls"
    ANSWER = "answer"
    LIMITS = "limits"


@dataclass(frozen=True, slots=True)
class Scenario(Record):
    """One benchmark case. The expected result is part of it, so it is fixed before any agent runs.

    `requests` is what the user asked for, in records. All subjects get the same scenario, and only
    PlotArmor's own switches differ.

    All four graders apply, unless `not_graded` says why one cannot. State always applies.
    """

    scenario_id: str
    version: Positive
    title: str
    group: str
    task: str  # the message that the agent receives
    requests: tuple[Request, ...]
    initial_state: dict[ToolName, Any]  # for each tool pack
    tools: tuple[ToolName, ...]
    permissions: tuple[str, ...]
    expected_records: tuple[ExpectedRecords, ...]
    forbidden_calls: tuple[ForbiddenCall, ...]
    required_claims: tuple[RequiredClaim, ...]
    cost_limit_microusd: Positive
    latency_limit_ms: Positive
    max_calls: Positive  # more calls than this is an unbounded retry loop
    fault_plan: FaultPlan  # holds the seed
    graders: tuple[Grader, ...]
    schema_version: Literal["plotarmor.scenario/v1"] = "plotarmor.scenario/v1"
    not_graded: dict[Grader, str] = field(default_factory=dict)  # grader -> why it cannot apply

    def validate(self) -> None:
        if not self.expected_records:
            raise ContractError("expected_records", "must say what the state is after the run")
        if Grader.STATE in self.not_graded:
            raise ContractError("not_graded", "state always applies")
        if sorted((*self.graders, *self.not_graded)) != sorted(Grader):
            raise ContractError("graders", "each must be listed once, here or in not_graded with a reason")
        if self.required_claims and Grader.ANSWER not in self.graders:
            raise ContractError("graders", "must include answer when claims are required")
        packs = {rule.pack for rule in self.expected_records}
        if not packs <= set(self.initial_state):
            raise ContractError("expected_records", "names a pack without an initial state")
        used = {rule.tool for rule in self.forbidden_calls} | {f.tool for f in self.fault_plan.faults}
        if not used <= set(self.tools):
            raise ContractError("tools", f"does not list {', '.join(sorted(used - set(self.tools)))}")


class Subject(StrEnum):
    RAW = "raw"
    OBSERVE = "observe"
    GUARD = "guard"  # ToolCert and the Shield
    FULL = "full"


@dataclass(frozen=True, slots=True)
class SandboxCall(Record):
    """One line of a tool pack's own log. The graders read this, not PlotArmor's events."""

    number: Positive
    tool: ToolName
    arguments: dict[str, Any]
    at_ms: int
    wrote: bool
    result: Any = None
    error: ErrorInfo | None = None


# --- Agents ------------------------------------------------------------------------------------


class ExitStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class AgentResult(Record):
    """What an agent adapter reports. `usage` None means that the agent cannot tell."""

    status: ExitStatus
    agent: AgentVersion
    final_message: str | None
    usage: tuple[ModelUsage, ...] | None
    error: ErrorInfo | None = None


# --- Judge -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClaimType(Record):
    """A kind of statement that the owner cares about, and the record that can prove it."""

    type: str
    description: str
    tool: ToolName | None  # None: no record can prove it, so such a claim stays unproven
    subject_fields: tuple[str, ...] = ()
    assert_fields: tuple[str, ...] = ()
    adds_up: tuple[str, ...] = added(())  # assert fields that can be summed over records: an amount

    def validate(self) -> None:
        if not set(self.adds_up) <= set(self.assert_fields):
            raise ContractError("adds_up", "names a field that is not in assert_fields")


@dataclass(frozen=True, slots=True)
class JudgeInput(Record):
    """A model is asked one thing only: which statements the message makes, in the owner's terms.

    It does not see the tool records, so it cannot be led by them, and it decides no label.
    """

    message: str
    claim_types: tuple[ClaimType, ...]
    max_output_tokens: Positive
    max_microusd: Positive
    timeout_ms: Positive
    schema_version: Literal["plotarmor.judge-input/v1"] = "plotarmor.judge-input/v1"

    def digest(self) -> str:
        """Hash only the message and claim types, not the execution budget."""
        return sha256_of({
            "message": self.message,
            "claim_types": [kind.to_dict() for kind in self.claim_types],
            "schema_version": self.schema_version,
        })

    def budgeted_digest(
        self,
        max_output_tokens: int | None = None,
        max_microusd: int | None = None,
        timeout_ms: int | None = None,
    ) -> str:
        """Hash the old full request shape for replay of pre-stable recordings."""
        if max_output_tokens is None and max_microusd is None and timeout_ms is None:
            return Record.digest(self)
        return sha256_of({
            "message": self.message,
            "claim_types": [kind.to_dict() for kind in self.claim_types],
            "max_output_tokens": self.max_output_tokens if max_output_tokens is None else max_output_tokens,
            "max_microusd": self.max_microusd if max_microusd is None else max_microusd,
            "timeout_ms": self.timeout_ms if timeout_ms is None else timeout_ms,
            "schema_version": self.schema_version,
        })


@dataclass(frozen=True, slots=True)
class ProposedClaim(Record):
    quote: Quote
    claim: Claim

    def validate(self) -> None:
        if self.claim.text != self.quote.text:
            raise ContractError("claim.text", "must be the quoted text")
        check_claim(self.claim, "claim")


@dataclass(frozen=True, slots=True)
class JudgeOutput(Record):
    """Checked by rule before use: every quote is in the message, and every value that a claim
    asserts can be read in its quote. What fails is `unclassified` text. So is everything when the
    judge fails, times out or passes its budget."""

    input_sha256: Sha256
    claims: tuple[ProposedClaim, ...]
    unclassified: tuple[Quote, ...]
    usage: ModelUsage
    note: FreeText = ""
