"""What the lanes implement for each other: layers around a tool, faults, and the two stores."""

from __future__ import annotations

import random
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, NamedTuple, Protocol, TypeVar

from plotarmor.contract import ContractError, Effect, RunResult
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    AgentResult,
    AgentVersion,
    Attempt,
    Body,
    Claim,
    ConfirmedBy,
    Event,
    ExternalAction,
    FaultSpec,
    JudgeInput,
    JudgeOutput,
    Payload,
    PriceTable,
    Record,
    RunContext,
    SandboxCall,
    Scenario,
    Settlement,
    ToolDef,
    UnverifiedCertificate,
)

R = TypeVar("R", bound=Record)

# --- Tools and calls ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FoundEffect:
    """An effect in the target system. `fields` holds at least the identity and content fields, under
    the names of the arguments. `result` is what the tool returns for this effect, or None if that
    cannot be rebuilt."""

    effect_id: str
    fields: Mapping[str, Any]
    result: Any = None


@dataclass(frozen=True, slots=True)
class FoundTotal:
    """The number that `ToolDef.total` names. `of` says whose it is, such as the customer, and is blank if
    there is only one. Two tools that move the same number must give it the same `field` and `of`."""

    value: float | Decimal
    of: str = ""


class JobState(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # it has ended, and has written nothing
    UNKNOWN = "unknown"  # also if the system does not find the job: that proves nothing


@dataclass(frozen=True, slots=True)
class JobStatus:
    """What the system says about a job. A job that has succeeded may name what it made, and give the
    result that a repeated call gets. Without one, it gets the answer that accepted the job."""

    state: JobState
    effect_id: str | None = None
    result: Any = None


@dataclass(frozen=True, slots=True)
class Tool:
    """A tool definition with the code behind it.

    `read_back` takes the identity fields and returns every effect that has them, or raises if it
    cannot tell. A write that is still going on is one of them, and a write that failed is none: what
    is not returned did not happen, and may be made again. It must read the target system itself, not a cache. It may be async if the tool is.
    It gets the identity in its normal form, such as text without spaces around it, and must find an
    effect that was written with another form of it. It must read with the tenant's own access:
    PlotArmor cannot see whose effects it returns.

    `read_total` takes the identity fields too, and returns the FoundTotal for `ToolDef.total`, or raises.

    `job_status` is for `ToolDef.job`. It takes the id of a job and returns its JobStatus, or just the
    JobState. If it raises, the state is unknown. Without it, only `read_back` or `read_total` can tell.

    `write_part` is for sandbox tools: make some of the write and raise. The `partial_write` fault
    calls it with the arguments in place of the tool.
    """

    definition: ToolDef
    function: Callable[..., Any]
    read_back: Callable[[Mapping[str, Any]], Any] | None = None
    write_part: Callable[[Mapping[str, Any], random.Random], Any] | None = None
    read_total: Callable[[Mapping[str, Any]], Any] | None = None
    job_status: Callable[[str], Any] | None = None

    def __post_init__(self) -> None:
        if self.job_status is not None and self.definition.job is None:
            raise ValueError(f"{self.definition.name}: job_status needs job")
        if (self.read_total is None) != (self.definition.total is None):
            raise ValueError(f"{self.definition.name}: declare total and give read_total, or neither")
        if (self.read_back is None) != (self.definition.read_back is None):
            raise ValueError(f"{self.definition.name}: declare read_back and give its function, or neither")


@dataclass(frozen=True, slots=True)
class Invocation:
    """One call on its way to the tool. `arguments` maps parameter names to the agent's own objects;
    a layer reads them and never changes them. `execute` makes the real call."""

    context: RunContext
    tool: Tool
    call_id: str
    arguments: Mapping[str, Any]
    execute: Callable[[], Any]


class ToolError(Exception):
    """An error with a code that `ToolDef.errors` can name."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ToolTimeout(ToolError, TimeoutError):
    def __init__(self, message: str) -> None:
        super().__init__("timeout", message)


class WriteRefused(ToolError):
    """The Shield did not let a write through. `code` is the decision, such as `refuse_conflict`. The
    message is for the agent: it says what is known and what to do instead of trying again."""


def error_code(error: BaseException) -> str:
    """The error's own text `code`, or else the name of its class."""
    if isinstance(error, TimeoutError):
        return "timeout"
    code = getattr(error, "code", None)
    return code if isinstance(code, str) and code.strip() else type(error).__name__


# --- Layers ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Next:
    """Pass the call on. The layer receives what comes back, or the exception."""

    call: Invocation


@dataclass(frozen=True, slots=True)
class Do:
    """Run a function that may be async, such as `read_back`, and receive its result."""

    function: Callable[..., Any]
    args: tuple[Any, ...] = ()


@dataclass(frozen=True, slots=True)
class Sleep:
    seconds: float


Step = Next | Do | Sleep
Flow = Generator[Step, Any, Any]


class Layer(Protocol):
    """One step on the way to the tool, written once for sync and async tools.

    `handle` is a generator. It yields a Step and gets its result, and returns what the caller gets:

        def handle(self, call):
            before(call)
            try:
                result = yield Next(call)
            except BaseException as error:
                failed(call, error)
                raise
            after(call, result)
            return result

    Catch BaseException, because a cancelled call may have written too. One layer object serves many
    calls at once, from many threads.
    """

    def handle(self, call: Invocation) -> Flow: ...


# A fault is written like a layer. It uses only `rng` for chance, so the same plan does the same.
Fault = Callable[[FaultSpec, Invocation, random.Random], Flow]


# --- Stores ------------------------------------------------------------------------------------
# Every method is safe to call from many threads. A method that returns has stored the data for good;
# one that raises may or may not have.


class EventStore(Protocol):
    def append(self, event: Event) -> None:
        """Raise ContractError if the run already has an event with this `seq`."""

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        """The events after `after_seq` in order, at most 1,000. Empty if there are none."""


class RunLog(Protocol):
    """The one writer of a run's events. The recorder, the Shield and the faults share it."""

    def record(self, body: Body) -> bool:
        """Number and store an event before returning. It never raises: False means that the event
        is lost, which the log counts and reports in `run_ended`."""


class ActionStore(Protocol):
    """Every method is one atomic step, also between processes.

    A store decides with its own clock. The times that a caller gives come from any steady clock of
    the caller, and `now_ms` is what that clock says at the call. Only the lengths of time between
    them count: the store moves them to its own clock before it uses or saves them. So the times in a
    record are the store's, and make sense only next to `Claim.now_ms`. One exception: `Attempt.read_at_ms`
    is already on the store clock. Use it for `at_ms` and clear it before storage.

    `plotarmor.shield.rules` has these tables as functions without I/O.
    """

    def now_ms(self) -> int:
        """The time of the store. No later call gives an earlier time."""

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        """Decide what this call may do and, if it may write, store the claim first.

        A slot is live unless it is `failed`. A new write is permitted if no slot is live, or if there
        are fewer live slots than `action.allowed` and fewer with this content than
        `action.allowed_same`. The first row that applies wins:

        1. a new write is permitted: RUN in a `failed` slot, with the next attempt number, or else in a
           new slot;
        2. a slot with this content is `uncertain` or `accepted`, or `claimed` and past settles_at_ms:
           RESOLVE;
        3. a slot with this content is `claimed`: WAIT;
        4. a slot with this content is `done`: REPLAY, with the one that finished last, and rather one
           that a read-back confirmed, because the agent may not have seen its result yet;
        5. otherwise CONFLICT, with the live slot that was made last.
        """

    def claim_batch(
        self, actions: Sequence[ExternalAction], attempts: Sequence[Attempt], now_ms: int
    ) -> tuple[Claim, ...]:
        """Decide and store all item claims in one transaction, in the given fixed order."""

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        """Claim the slot of `record` again after its write is known not to have happened. None if
        the stored slot is no longer in the state and attempt of `record`: ask `claim` again. Raises
        ValueError if the attempt never settles: then only a person can know that."""

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        now_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        extra_effect_ids: tuple[str, ...] = (),
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
        settlement: Settlement | None = None,
        job: AcceptedJob | None = None,
    ) -> bool:
        """End the attempt of `record`, which is claimed, uncertain or accepted. `settles_at_ms` can move the
        settle time of the attempt to later, and never to earlier. False, with no change, if the stored
        slot has moved on.

        One effect never belongs to two slots with the same `target_key`. If another slot has
        `effect_id`:

        - confirmed by read-back or by a person, this one is not finished: False;
        - confirmed by the tool's own answer, or by the status of its job, it takes the effect from a slot
          that has it by read-back, and that slot is `uncertain` again. If the other slot has it in another
          way, or had it before `attempt.at_ms` of this one, this slot is done without an `effect_id`.

        With `settlement` a person ends it, as done or as failed. Raises ValueError if the attempt is not
        past its settle time. The settlement is added to those of the slot, which stay for good. An attempt
        that never settles ends as failed in no other way: without a settlement this raises ValueError.

        With the state `accepted`, `job` is the job that the tool has started. The slot keeps it.
        If another slot of this tool in this project has the same job id, mark both jobs as shared.
        A change to this flag counts as a change of slot for both `finish` and `retry`.
        """

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        """All slots of an action, in order."""


class Page(NamedTuple):
    records: tuple[Any, ...]
    next_cursor: str | None  # None: this is the last page


class RecordStore(Protocol):
    """Everything that is computed from events, and the inputs that people upload.

    `kind` is a record class of `plotarmor.schema`, and `id` its first `..._id` field that is not a
    scope (a price table and a scenario use their digest). Records are never changed. Storing the
    same record again does nothing, and storing another one under its id raises Conflict. The one
    exception is an open Passport, which its final form replaces.
    """

    def put(self, org_id: str, project_id: str, record: Record) -> None:
        """Call `check_scope` first: a record is never stored for anyone but its owner."""

    def get(self, org_id: str, project_id: str, kind: type[R], id: str) -> R | None:
        """None also when the record belongs to someone else: the caller must not learn that it
        exists."""

    def list(
        self,
        org_id: str,
        project_id: str,
        kind: type[Record],
        *,
        where: Mapping[str, str] | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> Page:
        """Newest first, at most 200. `where` holds top-level fields and their exact values."""


def check_scope(org_id: str, project_id: str, record: Record | RunResult) -> None:
    """Raise ContractError unless the record belongs to this project, or names no project at all as a
    price table does. A record that can name one, and does not, is refused."""
    if isinstance(record, UnverifiedCertificate):
        record = record.read_unverified()  # whose it is, not whether it is good
    owner: Any = record
    for part in ("assessment", "action", "scope"):
        owner = getattr(owner, part, owner)
    if isinstance(owner, (PriceTable, Scenario, ToolDef)):
        return
    found = getattr(owner, "org_id", None), getattr(owner, "project_id", None)
    if found != (org_id, project_id):
        raise ContractError(type(record).__name__, "belongs to another organization or project")


class Conflict(Exception):
    """Another record is stored under this id."""


# --- Agents and sandboxes ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AgentTool:
    """A tool as the agent sees it. `call` takes keyword arguments and is already wrapped, or not:
    the agent cannot tell."""

    name: str
    description: str
    input_schema: Mapping[str, Any]
    call: Callable[..., Any]


class AgentAdapter(Protocol):
    """Runs one agent. The in-process, MCP, HTTP, CLI and TypeScript adapters all look like this, and
    the agent needs no code for PlotArmor or the benchmark."""

    def version(self) -> AgentVersion: ...

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        """Give the agent one message and wait for its final answer. It returns, also when the agent
        fails or passes the deadline, and never raises for a fault of the agent."""

    def stop(self) -> None:
        """End a run from another thread. `run` then returns with status `stopped`."""


class ToolPack(Protocol):
    """A fake system with its tools. All of its state is in the object, so two never share any."""

    name: str

    def reset(self, state: Any) -> None:
        """Forget everything and start from `state`, which has the form of `state()`."""

    def tools(self) -> dict[str, Tool]:
        """By the name in the definition of the tool."""

    def state(self) -> dict[str, list[dict[str, Any]]]:
        """A copy of all records by collection, such as {"refunds": [{"id": ..., ...}]}."""

    def effects(self) -> Sequence[Effect]:
        """What the tools wrote since the reset, one for each record that a call created or changed."""

    def calls(self) -> Sequence[SandboxCall]:
        """The pack's own log, in order: each time a tool really ran."""


class Judge(Protocol):
    def split(self, request: JudgeInput) -> JudgeOutput:
        """May raise. The caller then treats the whole message as unclassified text."""
