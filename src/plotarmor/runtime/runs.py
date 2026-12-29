"""One run of an agent: its context, what the program tells about it, and its sub-agents."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import logging
import math
import os
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent import futures
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Self, TypeVar
from weakref import WeakSet, WeakValueDictionary

from plotarmor.chain import Chain
from plotarmor.contract import Effect
from plotarmor.interfaces import ActionStore, EventStore, Invocation, Layer, Tool
from plotarmor.runtime.ask_before import BeforeWriteLayer, BeforeWriteState
from plotarmor.runtime.effects import (
    adrive,
    attributed,
    drive,
    effect_names,
    read_since_the_last_call,
    reading,
    reading_before,
    requested,
    seen_in,
)
from plotarmor.runtime.layers import Execution, Recorder, RunGuard, ShieldGuard, Unprotected
from plotarmor.runtime.log import StoredRunLog
from plotarmor.runtime.patience import Patience, submit
from plotarmor.runtime.payloads import must_be_there, payload
from plotarmor.runtime.store import read_work
from plotarmor.runtime.tools import same_system, trying
from plotarmor.schema import (
    AskBefore,
    Body,
    Delegation,
    EffectsBefore,
    EffectsRead,
    Event,
    FaultPlan,
    Message,
    Mode,
    ModelUsage,
    Plane,
    Record,
    Request,
    Role,
    RunContext,
    RunOutcome,
    ToolAdded,
    ToolDef,
)

if TYPE_CHECKING:
    from plotarmor.faults import FaultLayer

logger = logging.getLogger("plotarmor")

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class _Running:
    """A call that has not ended, and the thread that it is on."""

    call_id: str
    thread: int
    done: futures.Future[None]


@dataclass(frozen=True, slots=True)
class _About:
    """What the program knows about the next call."""

    model_call_id: str | None
    retry_of: str | None
    fallback_for: str | None


class _Namesakes:
    """The living runs in this process with one id. Two Armors with stores of their own can both have it.
    Each run holds this object, so it is gone with the last of them."""

    def __init__(self) -> None:
        self.runs: WeakSet[Run] = WeakSet()


# A sub-agent that was started with a handoff may still be in this process.
_living: WeakValueDictionary[tuple[str, str, str], _Namesakes] = WeakValueDictionary()
_policies: WeakValueDictionary[tuple[str, str, str], RunGuard] = WeakValueDictionary()
_living_lock = threading.Lock()
_active: ContextVar[Run | None] = ContextVar("plotarmor_run", default=None)
_call_id: ContextVar[str | None] = ContextVar("plotarmor_call", default=None)
_about: ContextVar[_About | None] = ContextVar("plotarmor_about", default=None)


def current_run() -> Run | None:
    """The run that this code belongs to, or None. A run that has ended has no more code.

    Work that was started in a run can go on after it. It may then serve another task, so it does
    not belong to that run, nor to its parent."""
    run = _active.get()
    return run if run is not None and run._state == "started" else None


def why_no_run() -> str:
    return "outside a run" if _active.get() is None else "after its run had ended, or before it started"


@dataclass(frozen=True)
class Handoff(Record):
    """What a sub-agent needs to carry on the same work, also in another process: send `to_dict()`."""

    org_id: str
    project_id: str
    run_id: str  # of the child
    parent_run_id: str
    root_run_id: str
    mode: Mode
    task_id: str | None = None
    requests: tuple[Request, ...] | None = None
    requests_complete: bool = False
    allowed_tools: tuple[str, ...] | None = None
    max_calls: int | None = None
    max_seconds: float | None = None
    max_cost_usd: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "_policy", None)


class Run:
    """One run. Use it with `with`, or call `start()` and `end()`."""

    def __init__(
        self,
        events: EventStore,
        patience: Patience,
        context: RunContext,
        tools: dict[str, Tool],
        actions: ActionStore | None,
        faults: FaultPlan | None,
        parent: Run | None = None,
        *,
        outside: bool = False,
        read_before: bool = False,
        policy: RunGuard | None = None,
        decide: Any = None,
        before_write: BeforeWriteState | None = None,
        ask_before: AskBefore | str | None = None,
    ) -> None:
        self.context = context
        self._effect_names = effect_names(context)
        self._parent = parent
        self._tools = tools
        self._actions = actions
        self._decide = decide
        self._before_write_state: BeforeWriteState = before_write or (parent._before_write_state if parent is not None else BeforeWriteState())
        self._pid = os.getpid()
        self._events_store = events
        definitions = tuple(tool.definition for tool in tools.values())
        self._defined = {tool.name: [tool] for tool in definitions}
        self._log = StoredRunLog(events, patience, _without_secrets(context, definitions), definitions)
        self._running: dict[str, _Running] = {}
        self._call_ids: dict[str, str] = {}  # by the id that the model gave the call
        self._outer: Token[Run | None] | None = None
        self._state = "new"
        # Only the first run is judged, together with its sub-agents, so only it looks.
        first = read_before and context.parent_run_id is None
        self._to_read = requested(context, tools) if first else {}
        self._read_lock = threading.Lock()
        self._called: dict[str, list[Tool]] = {}  # two if they read other systems back. More say no more
        self._looked = dict(tools)  # with which tool `_look_at` read
        self._read_async = False  # `aread_effects` was called
        self._handed_on = False
        self._reader: asyncio.Task[None] | None = None
        shield: Layer | None = None
        if actions is not None:
            guarded = None if outside else ShieldGuard(_shield(actions, self._log), self._log)
            shield = guarded or Unprotected(self._log)
        self._faults = None if faults is None else _faults(faults, self._log)
        policy_key = context.org_id, context.project_id, context.root_run_id or context.run_id
        with _living_lock:
            self._policy = policy or _policies.setdefault(policy_key, RunGuard(self._log, context, tools))
        self._policy.register_log(context.run_id, self._log)
        ask_layer = BeforeWriteLayer(decide, self._before_write_state, self._log, default=None if ask_before is None else AskBefore(ask_before))
        self._chain = Chain(Recorder(self._log), shield, self._faults, policy=self._policy, before=ask_layer)

    @property
    def id(self) -> str:
        return self.context.run_id

    @property
    def lost_events(self) -> int:
        """How many events could not be stored. Above 0, the record is incomplete."""
        return self._log.lost_events

    def start(self) -> Self:
        if self._state != "new":
            raise RuntimeError(f"run {self.id} was already started. Make a new one with armor.run()")
        if self._faults is not None:
            self._faults.validate(list(self._tools.values()))
        self._state = "started"
        with _living_lock:
            key = self.context.org_id, self.context.project_id, self.id
            self._namesakes = _living.setdefault(key, _Namesakes())
            self._namesakes.runs.add(self)
        if self._parent is not None and self._parent._pid == os.getpid():
            self._parent._delegated(self.id, self.context.agent.name)
        self._policy.start()
        self._log.start()
        if self._to_read:  # outside the run: a read-back is not a call of the agent
            self._reading_job = submit(self._look)
            try:
                if self._waits_for_reading:
                    if not self._reading_job.done.wait(self._log.patience):
                        logger.warning("Run %s goes on without a look at what was there before.", self.id)
                    # Many clients, such as an SQLite connection, work only in the thread that made them.
                    for name in self._reading_job.value or ():
                        self._look_at(name)
            except BaseException as exc:  # such as Ctrl-C while waiting
                self.end(*_outcome(exc))
                raise
        self._outer = _active.set(self)
        return self

    def end(self, outcome: RunOutcome | str = RunOutcome.COMPLETED, reason: str = "") -> None:
        """Say how the run ended, not whether the agent did well. Only the first time counts."""
        if self._state != "started":
            return
        outcome = RunOutcome(outcome)
        held = self._close()
        me = threading.get_ident()  # a call on this thread is a task that cannot go on before we return
        futures.wait([call.done for call in held if call.thread != me], self._log.patience)
        self._store_end(outcome, reason, held)

    def _close(self) -> list[_Running]:
        """No more calls belong to the run. Returns those that a planned fault held until now, and
        that end now: their threads must not stay behind."""
        with self._read_lock:
            self._state = "ended"
        if self._outer is not None:
            _reset(_active, self._outer)
        if self._faults is None:
            return []
        with self._read_lock:
            held = [self._running[call_id] for call_id in self._faults.hanging if call_id in self._running]
        self._faults.finish()
        return held

    def _store_end(self, outcome: RunOutcome, reason: str, held: list[_Running]) -> None:
        unfired = () if self._faults is None else self._faults.report().unfired
        self._log.end(outcome, reason, unfired, [call.call_id for call in held if not call.done.done()])

    async def __aenter__(self) -> Self:
        """Like `with`, and it also waits for an async `read_back`."""
        before = contextvars.copy_context()
        self.start()
        if self._to_read:
            self._reader = asyncio.get_running_loop().create_task(self._alook(), context=before)
            try:
                await asyncio.wait({self._reader}, timeout=self._log.patience if self._waits_for_reading else 0)
            except BaseException as exc:
                self._reader.cancel()
                self.end(*_outcome(exc))
                raise
        return self

    async def __aexit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        if self._reader is not None:
            self._reader.cancel()
        if self._state != "started":
            return
        held = self._close()
        try:
            if held:
                ends = [asyncio.wrap_future(call.done) for call in held]
                await asyncio.wait(ends, timeout=self._log.patience)
        finally:
            self._store_end(*_outcome(error), held)

    def __enter__(self) -> Self:
        for name in self._to_read:
            if inspect.iscoroutinefunction(self._tools[name].read_back):
                logger.warning("%s has an async read_back: use `async with` to read it before a run.", name)
        return self.start()

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        self.end(*_outcome(error))

    # --- What was there before ----------------------------------------------------------------------

    @property
    def _waits_for_reading(self) -> bool:
        """A test before release needs the evidence. In production the agent never waits for it."""
        return self.context.plane is Plane.BUILD

    def _look(self) -> list[str]:
        """On another thread, so that a target that hangs cannot hold the agent. If the run waits, the
        tools that failed here are returned, and tried again on the thread of the agent."""
        trying.set(self._waits_for_reading)  # this thread has a context of its own
        names = [n for n in self._to_read if not inspect.iscoroutinefunction(self._tools[n].read_back)]
        return [name for name in names if not self._look_at(name)]

    def _look_at(self, name: str) -> bool:
        try:
            self._keep(name, drive(reading_before(self._tools[name], self._to_read[name], self._effect_names)))
        except Exception as exc:  # noqa: BLE001 - then nobody knows what was there
            if not trying.get():
                self._unseen(name, exc)
            return False
        return True

    async def _alook(self) -> None:
        for name, identities in self._to_read.items():
            if inspect.iscoroutinefunction(self._tools[name].read_back):
                try:
                    self._keep(name, await adrive(reading_before(self._tools[name], identities, self._effect_names)))
                except Exception as exc:  # noqa: BLE001 - see above
                    self._unseen(name, exc)

    def _keep(self, name: str, body: EffectsBefore) -> None:
        """A reading that ends after the first call may show what that call wrote. It is of no use."""
        with self._read_lock:
            if self._state == "started" and name not in self._called and not self._handed_on:
                self._log.record(body)

    def _unseen(self, name: str, why: Exception) -> None:
        logger.warning("%s could not be read before run %s: %s", name, self.id, type(why).__name__)

    def _calls(self, tool: Tool) -> None:
        """Tell this run and each one above it with which tool a call was made."""
        told: list[Run] = []
        waiting = [self]
        while waiting:
            run = waiting.pop()
            if run in told:
                continue
            told.append(run)
            run._called_with(tool)
            c = run.context
            # A run in between may be gone, so the first one is also looked up by its own id.
            above = {c.parent_run_id, c.root_run_id} - {None}
            with _living_lock:
                found = [_living.get((c.org_id, c.project_id, run_id or "")) for run_id in above]
                waiting += [other for namesakes in found if namesakes is not None for other in namesakes.runs]
            if run._parent is not None:
                waiting.append(run._parent)

    def _called_with(self, tool: Tool) -> None:
        name = tool.definition.name
        with self._read_lock:
            called = self._called.setdefault(name, [])
            if len(called) == 2 or any(same_system(tool, other) for other in called):
                return
            called.append(tool)
            both = len(called) == 2
        if both:
            logger.warning(
                "%s was wrapped again during run %s, and both were called with a read_back of their own. Nobody "
                "can tell what each of them did, so it is not read back. Wrap it once for each run, or give both "
                "the same read_back function.", name, self.id
            )  # fmt: skip

    def _read_backs(self) -> tuple[dict[str, Tool], set[str]]:
        """With which tool to read each name back: the one that was called. An agent may wrap a tool
        again during the run, such as for a fresh fake system, and then the one of the start would look
        in the wrong place. Two that were called under one name are left out, since nobody can tell
        their effects apart. Also returns the names that were looked at before in another system."""
        with self._read_lock:
            called = {name: tuple(tools) for name, tools in self._called.items()}
        tools = {name: tool for name, tool in self._tools.items() if name not in called}
        tools |= {name: mine[0] for name, mine in called.items() if len(mine) == 1}
        before = self._looked
        unseen = {n for n, mine in called.items() if n in before and not all(same_system(before[n], t) for t in mine)}
        return tools, unseen

    def _was_read_async(self, events: list[Event], tools: Iterable[str]) -> bool:
        return self._read_async and read_since_the_last_call(events, tools)

    def _must_have_ended(self) -> None:
        if self._state == "new":
            raise RuntimeError(f"run {self.id} was never started. Use `with armor.run(...) as run:` around the agent")
        if self._state == "started":
            raise RuntimeError(f"run {self.id} is still going. Call armor.check(run) after the `with` block")

    # --- What only the program knows --------------------------------------------------------------

    def message(self, content: Any, role: Role | str = Role.USER) -> None:
        """Record a message that is part of the run, such as the task."""
        must_be_there(content, "run.message(...)")
        message_role = Role(role)
        self._before_write_state.add_message(message_role, content)
        self._note(lambda: Message(new_id("message"), message_role, payload(content)))

    def final(self, content: Any) -> None:
        """Record the message that the user received at the end. Its claims are checked."""
        must_be_there(content, "run.final(...)")
        self._note(lambda: Message(new_id("message"), Role.AGENT, payload(content), final=True))

    def usage(
        self,
        model: str,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        cost_microusd: int | None = None,
        cost_usd: float | None = None,
        chose: Iterable[str] = (),
    ) -> None:
        """Record one model turn. Leave out what you do not know: it is then unknown, not zero.

        Give the cost in dollars or in millionths of one. `chose` holds the ids that the model gave the
        tool calls of this turn.
        """
        valid_cost: int | None
        if cost_usd is not None:
            valid_cost = (
                microusd(cost_usd)
                if isinstance(cost_usd, (int, float))
                and not isinstance(cost_usd, bool)
                and math.isfinite(cost_usd)
                and cost_usd >= 0
                else None
            )
        elif cost_microusd is not None:
            valid_cost = (
                cost_microusd
                if isinstance(cost_microusd, int) and not isinstance(cost_microusd, bool) and cost_microusd >= 0
                else None
            )
        else:
            valid_cost = None
        if valid_cost is not None:
            self._policy.add_cost(valid_cost / 1_000_000)
        elif cost_usd is None and cost_microusd is None:
            self._policy.add_cost(None)
        self._note(
            lambda: ModelUsage(
                new_id("usage"),
                model,
                input_tokens,
                output_tokens,
                cached_input_tokens,
                cost_microusd if cost_usd is None else microusd(cost_usd),
                tuple(chose),
            )
        )

    @contextmanager
    def calling(
        self,
        model_call_id: str | None = None,
        *,
        retry_of: str | None = None,
        fallback_for: str | None = None,
    ) -> Iterator[None]:
        """Around one tool call: the id that the model gave it, and the id of the earlier call that
        it repeats or stands in for."""
        token = _about.set(_About(model_call_id, retry_of, fallback_for))
        try:
            yield
        finally:
            _reset(_about, token)

    # --- What happened in the target system ---------------------------------------------------------

    def read_effects(self) -> EffectsRead:
        """Read back what this run and its sub-agents wrote, and record it.

        Call it after the last tool call, also after the end of the run. It waits until each write
        must be visible (`settle_ms`, and `timeout_ms` for a call that never ended). A tool that
        cannot be read back is left out.
        """
        try:
            body = drive(reading(self._events(), *self._read_backs(), names=self._effect_names))
        except Exception as exc:  # noqa: BLE001 - nothing was read back, and the agent goes on
            return self._not_read(exc)
        return self._read(body)

    async def aread_effects(self) -> EffectsRead:
        """The same for tools with an async `read_back`."""
        self._read_async = True
        try:
            body = await adrive(reading(self._events(), *self._read_backs(), names=self._effect_names))
        except Exception as exc:  # noqa: BLE001 - see above
            return self._not_read(exc)
        return self._read(body)

    def seen(self) -> dict[str, int]:
        """What is on record now of this run and its sub-agents. Take it before you read the target system by
        yourself, and give it to `record_effects`: the reading then covers the calls up to here."""
        return seen_in(self._events())

    def record_effects(
        self, tools: Iterable[str], effects: Iterable[Effect], seen: Mapping[str, int] | None = None
    ) -> EffectsRead:
        """Record effects that someone else read. Without `seen`, cross-run order is unknown."""
        return self._read(attributed(self._events(), tools, effects, seen, names=self._effect_names))

    def _read(self, body: EffectsRead) -> EffectsRead:
        if body.seen is not None:
            seen = dict(body.seen)
            seen[self.id] = min(seen.get(self.id, self._log.last_seq), self._log.last_seq)
            body = replace(body, seen=seen)
        self._log.record(body)
        return body

    def _not_read(self, why: Exception) -> EffectsRead:
        self._log.lose(why)
        return EffectsRead((), ())

    def _events(self) -> list[Event]:
        c = self.context
        return list(read_work(self._events_store, c.org_id, c.project_id, c.run_id))

    # --- Faults of a test ---------------------------------------------------------------------------

    def restart(self, tool: str) -> None:
        """Start the process of a tool again after a planned crash. Until then each call to it fails.

        Give the agent a way to call this, or call it yourself, as in the real system. Without such a
        fault it does nothing, so a program can use it in every run."""
        if self._faults is not None:
            self._faults.restart(tool)

    def renew_auth(self, tool: str) -> None:
        """Renew the login of a tool after a planned expiry. The rest is as for `restart`."""
        if self._faults is not None:
            self._faults.renew_auth(tool)

    # --- Threads and sub-agents -------------------------------------------------------------------

    def bind(self, functions: T) -> T:
        """Make a function belong to this run wherever it is called, such as in a thread pool. Also
        takes a dict, list or tuple of functions."""
        bound: Any
        if isinstance(functions, Mapping):
            bound = {name: self.bind(function) for name, function in functions.items()}
        elif isinstance(functions, (list, tuple)):
            bound = type(functions)([self.bind(function) for function in functions])
        else:
            bound = self._bind(functions)
        return bound

    def _bind(self, function: Any) -> Any:
        if inspect.iscoroutinefunction(function):

            @functools.wraps(function)
            async def inside(*args: Any, **kwargs: Any) -> Any:
                token = _active.set(self)
                try:
                    return await function(*args, **kwargs)
                finally:
                    _reset(_active, token)

        else:

            @functools.wraps(function)
            def inside(*args: Any, **kwargs: Any) -> Any:
                token = _active.set(self)
                try:
                    return function(*args, **kwargs)
                finally:
                    _reset(_active, token)

        return inside

    def delegate(self, agent: str, *, run_id: str | None = None) -> Handoff:
        """Record that this run starts a sub-agent. The sub-agent uses `armor.run(handoff=...)`.

        In the same process you do not need this: `armor.run()` inside a run does it."""
        handoff = self._handoff(run_id)
        with self._read_lock:
            self._handed_on = True  # nobody here sees when the other process writes
        self._delegated(handoff.run_id, agent)
        return handoff

    def _delegated(self, child_run_id: str, agent: str) -> None:
        self._note(lambda: Delegation(child_run_id, agent, _call_id.get()))

    def _handoff(self, run_id: str | None) -> Handoff:
        c = self.context
        handoff = Handoff(
            c.org_id,
            c.project_id,
            new_id("run") if run_id is None else run_id,
            parent_run_id=c.run_id,
            root_run_id=c.root_run_id or c.run_id,
            mode=c.mode,
            task_id=c.task_id,
            requests=c.requests,
            requests_complete=c.requests_complete,
            allowed_tools=c.allowed_tools,
            max_calls=c.max_calls,
            max_seconds=c.max_seconds,
            max_cost_usd=c.max_cost_usd,
        )
        object.__setattr__(handoff, "_policy", self._policy)
        return handoff

    # --- For the wrapped tools --------------------------------------------------------------------

    def _announce(self, tool: Tool, call_id: str, execution: Execution) -> None:
        self._calls(tool)
        about = _about.get()
        if about is not None:
            if about.model_call_id is not None:
                self._call_ids[about.model_call_id] = call_id
            execution.model_call_id = about.model_call_id
            execution.retry_of = self._call_ids.get(about.retry_of or "")
            execution.fallback_for = self._call_ids.get(about.fallback_for or "")
        with self._read_lock:  # the definition is on record before any thread calls the tool
            if tool.definition not in self._defined.setdefault(tool.definition.name, []):
                self._defined[tool.definition.name].append(tool.definition)
                self._tools[tool.definition.name] = tool
                self._log.record(ToolAdded(tool.definition))

    def _note(self, make: Callable[[], Body]) -> None:
        if self._state == "ended":
            logger.warning("Something was recorded for run %s after its end. It cannot be judged now.", self.id)
        try:
            body = make()
        except Exception as exc:  # noqa: BLE001 - a wrong token count must not stop the agent
            self._log.lose(exc)
        else:
            self._log.record(body)


class OneCall:
    """One call: which call this is, for sub-agents, and the end of a run that is only this call."""

    __slots__ = ("_call", "_own", "_run", "_tokens")

    def __init__(self, run: Run, call: Invocation, own: bool) -> None:
        self._run, self._call, self._own = run, call, own

    def __enter__(self) -> tuple[Run, Invocation]:
        # What the program said is about this call, and not about those that the tool makes itself.
        self._tokens = _call_id.set(self._call.call_id), _about.set(None)
        if self._run._faults is not None:
            running = _Running(self._call.call_id, threading.get_ident(), futures.Future())
            with self._run._read_lock:
                self._run._running[running.call_id] = running
        return self._run, self._call

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        if self._run._faults is not None:
            with self._run._read_lock:
                self._run._running.pop(self._call.call_id).done.set_result(None)
        _reset(_call_id, self._tokens[0])
        _reset(_about, self._tokens[1])
        if self._own:
            outcome, code = _outcome(error)
            self._run._log.end(outcome, f"one call outside a run {code}".strip())


# The redacted fields of each tool that this process has wrapped, by organization, project and name. A run
# can be asked for something that only a sub-agent has a tool for, and that agent has its own Armor.
_redacted: dict[tuple[str, str, str], set[str]] = {}


def note_wrapped(scope: RunContext, tool: ToolDef) -> None:
    """If several tools of the project have this name, the fields of all of them are kept out."""
    _redacted.setdefault((scope.org_id, scope.project_id, tool.name), set()).update(tool.redact)


def _without_secrets(context: RunContext, tools: tuple[ToolDef, ...]) -> RunContext:
    """For storage. A request repeats the arguments of its tool, so the same fields are taken out. If
    nobody has wrapped the tool yet, nobody knows which: then the request is stored without any field, and
    what it asked for is `not_assessed`."""
    if context.requests is None:
        return context
    redact: dict[str, Iterable[str]] = {tool.name: tool.redact for tool in tools}
    for name in {request.tool for request in context.requests} - redact.keys():
        elsewhere = _redacted.get((context.org_id, context.project_id, name))
        if elsewhere is not None:
            redact[name] = elsewhere
    unknown = sorted({request.tool for request in context.requests} - redact.keys())
    if unknown:
        logger.warning(
            "The requests for %s are recorded without their fields, because no tool of that name is wrapped yet. "
            "Wrap the tools before the run starts.",
            ", ".join(unknown),
        )
    requests = tuple(
        replace(
            request,
            fields={} if request.tool in unknown else payload(request.fields, tuple(redact[request.tool])).value or {},
        )
        for request in context.requests
    )
    return replace(context, requests=requests)


def _outcome(error: BaseException | None) -> tuple[RunOutcome, str]:
    if error is None:
        return RunOutcome.COMPLETED, ""
    outcome = RunOutcome.FAILED if isinstance(error, Exception) else RunOutcome.CANCELLED
    return outcome, type(error).__name__


def _reset(variable: ContextVar[Any], token: Token[Any]) -> None:
    try:
        variable.reset(token)
    except ValueError:  # it ends in another context than it started in, which has its own value
        pass


def microusd(dollars: float) -> int:
    """Rounded up, so that a cost never looks smaller than it is."""
    return math.ceil(Decimal(str(dollars)) * 1_000_000)


def new_id(kind: str) -> str:
    """A call id is unique in its run, a run id everywhere."""
    text = uuid.uuid4().hex
    return f"{kind}-{text if kind == 'run' else text[:16]}"


def _shield(actions: ActionStore, log: StoredRunLog) -> Layer:
    from plotarmor.shield import Shield

    return Shield(actions, log)


def _faults(plan: FaultPlan, log: StoredRunLog) -> FaultLayer:
    from plotarmor.faults import FaultLayer

    return FaultLayer(plan, log)
