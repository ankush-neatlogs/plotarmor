"""What the lanes implement for each other: layers around a tool, faults, and the two stores."""

from __future__ import annotations

import random
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from plotarmor.schema import (
    ActionRecord,
    ActionState,
    Attempt,
    Body,
    Claim,
    ConfirmedBy,
    Event,
    ExternalAction,
    FaultSpec,
    Payload,
    RunContext,
    ToolDef,
)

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
class Tool:
    """A tool definition with the code behind it.

    `read_back` takes the identity fields and returns every effect that has them, or raises if it
    cannot tell. It must read the target system itself, not a cache. It may be async if the tool is.
    `partial_write` is the tool owner's hook for a real partial effect. Faults never invent one.
    """

    definition: ToolDef
    function: Callable[..., Any]
    read_back: Callable[[Mapping[str, Any]], Any] | None = None
    partial_write: Callable[[Mapping[str, Any]], Any] | None = None

    def __post_init__(self) -> None:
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
    """Every method is one atomic step, also between processes."""

    def claim(self, action: ExternalAction, attempt: Attempt) -> Claim:
        """Decide what this call may do and, if it may write, store the claim first.

        `attempt.at_ms` is the current time. The first row that applies wins:

        1. a slot is `failed`: RUN in that slot, with the next attempt number;
        2. a slot with this content is `uncertain`, or `claimed` and past settles_at_ms: RESOLVE;
        3. there are fewer slots than `action.allowed`: RUN in a new slot;
        4. a slot with this content is `claimed`: WAIT;
        5. a slot with this content is `done`: REPLAY, with the one that finished last;
        6. otherwise CONFLICT.
        """

    def retry(self, record: ActionRecord, attempt: Attempt) -> ActionRecord | None:
        """Claim the slot of `record` again after its write is known not to have happened. None if
        the stored slot is no longer in the state and attempt of `record`: ask `claim` again."""

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        at_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
    ) -> bool:
        """End the attempt of `record`, which is claimed or uncertain. `settles_at_ms` replaces the
        one of the attempt. False, with no change, if the stored slot has moved on."""

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        """All slots of an action, in order."""
