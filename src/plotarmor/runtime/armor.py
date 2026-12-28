"""`Armor` wraps the tools of an agent and starts its runs. docs/wrapping-tools.md shows how."""

from __future__ import annotations

import functools
import inspect
import logging
import os
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any, Self, TypeVar, Unpack, overload

from plotarmor.chain import Chain
from plotarmor.contract import Effect
from plotarmor.interfaces import ActionStore, EventStore, Invocation, Layer, Tool
from plotarmor.runtime.effects import adrive, attributed, drive, reading
from plotarmor.runtime.layers import Execution, Recorder, ShieldGuard, Unprotected
from plotarmor.runtime.log import StoredRunLog
from plotarmor.runtime.patience import PatientActions, Patience
from plotarmor.runtime.payloads import payload
from plotarmor.runtime.store import SqliteEventStore, read_work
from plotarmor.runtime.tools import Binder, Declared, check_function, describe
from plotarmor.schema import (
    AgentVersion,
    Body,
    Delegation,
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
    ToolDef,
)

logger = logging.getLogger("plotarmor")

T = TypeVar("T")
F = TypeVar("F", bound=Callable[..., Any])
StorePath = str | os.PathLike[str]


@dataclass(frozen=True, slots=True)
class _About:
    """What the program knows about the next call."""

    model_call_id: str | None
    retry_of: str | None
    fallback_for: str | None


@dataclass(frozen=True, slots=True)
class _Wrapped:
    """Marks a wrapped tool. A decorator around it copies the mark, so it says whose it is."""

    tool: Tool
    wrapper: Callable[..., Any]


_active: ContextVar[Run | None] = ContextVar("plotarmor_run", default=None)
_call_id: ContextVar[str | None] = ContextVar("plotarmor_call", default=None)
_about: ContextVar[_About | None] = ContextVar("plotarmor_about", default=None)


def current_run() -> Run | None:
    """The run that this code belongs to, or None."""
    return _active.get()


@dataclass(frozen=True, slots=True)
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


class Armor:
    """Set up once for one version of an agent. It is safe to share between threads.

    `events` and `actions` are stores, or paths of SQLite files. Guard mode needs `actions`: it is
    the memory of the Shield. In observe mode it is optional, and shows what guard mode would do.

    `store_timeout` is the longest time in seconds that a call waits for a store.
    """

    def __init__(
        self,
        agent: str | AgentVersion,
        version: str | None = None,
        *,
        events: EventStore | StorePath,
        actions: ActionStore | StorePath | None = None,
        organization: str = "local",
        project: str = "default",
        mode: Mode | str = Mode.OBSERVE,
        plane: Plane | str = Plane.PRODUCTION,
        synthetic: bool = False,
        certificate_id: str | None = None,
        store_timeout: float = 2.0,
    ) -> None:
        if isinstance(agent, str):
            if version is None:
                raise TypeError('name the version of the agent: Armor("my-agent", "1", ...)')
            agent = AgentVersion(agent, version)
        elif version is not None:
            raise TypeError("the AgentVersion already has a version")
        if Mode(mode) is Mode.GUARD and actions is None:
            raise ValueError('guard mode needs a place for its claims: Armor(..., actions="claims.db")')
        self.events: EventStore = SqliteEventStore(events) if isinstance(events, (str, os.PathLike)) else events
        self._context = RunContext(
            organization,
            project,
            "template",
            agent,
            Plane(plane),
            Mode(mode),
            certificate_id=certificate_id,
            synthetic=synthetic,
        )
        self._patience = Patience(store_timeout)
        self._actions = None if actions is None else PatientActions(_action_store(actions), store_timeout)
        self._tools: dict[str, Tool] = {}
        self._told: set[str] = set()

    @property
    def tools(self) -> Mapping[str, Tool]:
        """The wrapped tools by name."""
        return dict(self._tools)

    # --- Wrapping ------------------------------------------------------------------------------

    @overload
    def tool(self, function: F, /, **declared: Unpack[Declared]) -> F: ...
    @overload
    def tool(self, function: None = None, /, **declared: Unpack[Declared]) -> Callable[[F], F]: ...

    def tool(self, function: Any = None, /, **declared: Unpack[Declared]) -> Any:
        """Wrap one function, as `@armor.tool`, `@armor.tool(side_effect="read")` or a call."""
        if function is None:
            return lambda later: self.tool(later, **declared)
        done = _tool_of(function)
        if done is not None and declared:
            raise TypeError(f"{done.definition.name} already has its definition")
        if done is None:
            check_function(function)
            done = describe(function, declared)
        elif not isinstance(function, Tool):  # it is wrapped, so a second time would record it twice
            self._register(done)
            return function
        self._register(done)
        return self._wrap(done)

    def wrap(self, tools: T, declare: Mapping[str, Declared] | None = None) -> T:
        """Wrap a function, or a dict, list or tuple of them, and return the same shape.

        `declare` maps the name of a tool to what `tool()` takes. In a dict, the key is the name.
        """
        declare = dict(declare or {})
        wrapped: Any
        if isinstance(tools, Mapping):
            wrapped = {}
            for name, function in tools.items():
                named = {} if _tool_of(function) else {"name": name}
                wrapped[name] = self.tool(function, **{**named, **declare.pop(name, {})})
        elif isinstance(tools, (list, tuple)):
            wrapped = type(tools)([self._wrap_one(function, declare) for function in tools])
        else:
            wrapped = self._wrap_one(tools, declare)
        if declare:
            raise ValueError(f"declare names {', '.join(sorted(declare))}, which is not one of the tools")
        return wrapped

    def _wrap_one(self, function: Any, declare: dict[str, Declared]) -> Any:
        name = getattr(function, "__name__", "")
        return self.tool(function, **declare.pop(name, {}))

    def _register(self, tool: Tool) -> None:
        name = tool.definition.name
        known = self._tools.get(name)
        if known is not None and known.definition != tool.definition:
            raise ValueError(f"two different tools are called {name!r}. Give one of them another name")
        self._tools[name] = tool

    def _wrap(self, tool: Tool) -> Callable[..., Any]:
        binder = Binder(tool)
        function = tool.function

        if inspect.iscoroutinefunction(function):

            async def wrapper(*args: Any, **kwargs: Any) -> Any:
                with self._prepare(tool, binder, args, kwargs) as (run, call):
                    return await run._chain.acall(call)

        else:

            def wrapper(*args: Any, **kwargs: Any) -> Any:
                with self._prepare(tool, binder, args, kwargs) as (run, call):
                    return run._chain.call(call)

        functools.update_wrapper(wrapper, function)
        if not hasattr(function, "__name__"):  # a partial
            wrapper.__name__ = wrapper.__qualname__ = tool.definition.name
        wrapper.__plotarmor__ = _Wrapped(tool, wrapper)  # type: ignore[attr-defined]
        return wrapper

    def _prepare(
        self, tool: Tool, binder: Binder, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> _OneCall:
        run = _active.get()
        own = run is None or run._pid != os.getpid()
        if own:
            run = self._run_for_one_call(tool.definition, run)
        assert run is not None
        execution = Execution(tool.function, args, kwargs)
        call_id = f"call-{uuid.uuid4().hex[:16]}"
        try:
            arguments = binder.bind(args, kwargs)
            run._announce(tool, call_id, execution)
        except Exception as exc:  # noqa: BLE001 - the call must go on
            run._log.lose(exc)
            arguments = dict(kwargs)
        return _OneCall(run, Invocation(run.context, tool, call_id, arguments, execution), own)

    # --- Runs ----------------------------------------------------------------------------------

    def run(
        self,
        *,
        task_id: str | None = None,
        requests: Iterable[Request] | None = None,
        run_id: str | None = None,
        faults: FaultPlan | None = None,
        handoff: Handoff | None = None,
    ) -> Run:
        """One run of the agent, to use as `with armor.run(...) as run:`.

        `task_id` names the piece of work, such as the ticket number. Use the same one when the work
        is started again, so that a write is recognized. `requests` is what was asked for, from a
        source outside the agent.

        Inside another run of the same project this is a sub-agent: it carries on the same work.
        With `handoff` it does so for a run in another process.
        """
        parent = _active.get()
        actions, inherited = self._actions, {}
        if handoff is not None:
            parent = None
            if not self._same_scope(handoff):
                raise ValueError("the handoff is from another organization or project")
        elif parent is not None and self._same_scope(parent.context):
            handoff = parent._handoff(run_id)
            actions, inherited = actions or parent._actions, parent._tools
        else:
            parent = None
        context = self._new_context(handoff, task_id, requests, run_id)
        if faults is not None and context.plane is Plane.PRODUCTION:
            raise ValueError('faults are for tests: use Armor(..., plane="build")')
        if context.mode is Mode.GUARD and actions is None:
            raise ValueError("this work is in guard mode, so the sub-agent needs actions=... too")
        return Run(self, context, {**inherited, **self._tools}, actions, faults, parent)

    def read(self, run_id: str) -> list[Event]:
        """The stored events of a run and of its sub-agents."""
        return list(read_work(self.events, self._context.org_id, self._context.project_id, run_id))

    def _new_context(
        self,
        handoff: Handoff | None,
        task_id: str | None,
        requests: Iterable[Request] | None,
        run_id: str | None,
    ) -> RunContext:
        base = self._context
        if handoff is not None and run_id not in (None, handoff.run_id):
            raise ValueError("the handoff already has a run_id")
        return RunContext(
            base.org_id,
            base.project_id,
            handoff.run_id if handoff else _new_run_id() if run_id is None else run_id,
            base.agent,
            base.plane,
            handoff.mode if handoff else base.mode,
            task_id=task_id if task_id is not None or not handoff else handoff.task_id,
            parent_run_id=handoff.parent_run_id if handoff else None,
            root_run_id=handoff.root_run_id if handoff else None,
            requests=tuple(requests) if requests is not None else handoff.requests if handoff else None,
            certificate_id=base.certificate_id,
            synthetic=base.synthetic,
        )

    def _same_scope(self, other: RunContext | Handoff) -> bool:
        return (other.org_id, other.project_id) == (self._context.org_id, self._context.project_id)

    def _run_for_one_call(self, tool: ToolDef, parent: Run | None) -> Run:
        """For a call outside any run, or in a process that was forked from a run.

        It is recorded, but nobody can say which work it belongs to, so the Shield cannot recognize
        a repeat. A forked process still knows the work of its parent.
        """
        if tool.name not in self._told:
            self._told.add(tool.name)
            where = "outside a run" if parent is None else "in a process forked from its run"
            logger.warning(
                "%s was called %s, so it is recorded as a run of its own. "
                "In a thread pool, submit run.bind(function).",
                tool.name,
                where,
            )
        if parent is not None and self._same_scope(parent.context):
            handoff = parent._handoff(None)
            actions, tools = self._actions or parent._actions, {**parent._tools, **self._tools}
            run = Run(self, self._new_context(handoff, None, None, None), tools, actions, None)
        else:
            run = Run(self, self._new_context(None, None, None, None), dict(self._tools), None, None)
            if self._actions is not None:
                run._chain = Chain(Recorder(run._log), Unprotected(run._log))
        run._log.start()
        return run


class Run:
    """One run. Use it with `with`, or call `start()` and `end()`."""

    def __init__(
        self,
        armor: Armor,
        context: RunContext,
        tools: dict[str, Tool],
        actions: ActionStore | None,
        faults: FaultPlan | None,
        parent: Run | None = None,
    ) -> None:
        self.context = context
        self._parent = parent
        self._tools = tools
        self._actions = actions
        self._pid = os.getpid()
        self._events_store = armor.events
        self._log = StoredRunLog(
            armor.events, armor._patience, context, tuple(tool.definition for tool in tools.values())
        )
        self._call_ids: dict[str, str] = {}  # by the id that the model gave the call
        self._outer: Token[Run | None] | None = None
        self._state = "new"
        shield = None if actions is None else ShieldGuard(_shield(actions, self._log), self._log)
        self._chain = Chain(Recorder(self._log), shield, None if faults is None else _faults(faults, self._log))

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
        self._state = "started"
        if self._parent is not None and self._parent._pid == os.getpid():
            self._parent._delegated(self.id, self.context.agent.name)
        self._outer = _active.set(self)
        self._log.start()
        return self

    def end(self, outcome: RunOutcome | str = RunOutcome.COMPLETED, reason: str = "") -> None:
        """Say how the run ended, not whether the agent did well. Only the first time counts."""
        if self._state != "started":
            return
        outcome = RunOutcome(outcome)
        self._state = "ended"
        if self._outer is not None:
            _reset(_active, self._outer)
        self._log.end(outcome, reason)

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        self.end(*_outcome(error))

    # --- What only the program knows --------------------------------------------------------------

    def message(self, content: Any, role: Role | str = Role.USER) -> None:
        """Record a message that is part of the run, such as the task."""
        self._note(lambda: Message(_new_id("message"), Role(role), payload(content)))

    def final(self, content: Any) -> None:
        """Record the message that the user received at the end. Its claims are checked."""
        self._note(lambda: Message(_new_id("message"), Role.AGENT, payload(content), final=True))

    def usage(
        self,
        model: str,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        cost_microusd: int | None = None,
        chose: Iterable[str] = (),
    ) -> None:
        """Record one model turn. Leave out what you do not know: it is then unknown, not zero.

        `chose` holds the ids that the model gave the tool calls of this turn.
        """
        self._note(
            lambda: ModelUsage(
                _new_id("usage"),
                model,
                input_tokens,
                output_tokens,
                cached_input_tokens,
                cost_microusd,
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
        return self._read(drive(reading(self._events(), self._tools)))

    async def aread_effects(self) -> EffectsRead:
        """The same for tools with an async `read_back`."""
        return self._read(await adrive(reading(self._events(), self._tools)))

    def record_effects(self, tools: Iterable[str], effects: Iterable[Effect]) -> EffectsRead:
        """Record effects that someone else read: all that `tools` had since the run started."""
        return self._read(attributed(self._events(), tools, effects))

    def _read(self, body: EffectsRead) -> EffectsRead:
        self._log.record(body)
        return body

    def _events(self) -> list[Event]:
        c = self.context
        return list(read_work(self._events_store, c.org_id, c.project_id, c.run_id))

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
        self._delegated(handoff.run_id, agent)
        return handoff

    def _delegated(self, child_run_id: str, agent: str) -> None:
        self._note(lambda: Delegation(child_run_id, agent, _call_id.get()))

    def _handoff(self, run_id: str | None) -> Handoff:
        c = self.context
        return Handoff(
            c.org_id,
            c.project_id,
            _new_run_id() if run_id is None else run_id,
            parent_run_id=c.run_id,
            root_run_id=c.root_run_id or c.run_id,
            mode=c.mode,
            task_id=c.task_id,
            requests=c.requests,
        )

    # --- For the wrapped tools --------------------------------------------------------------------

    def _announce(self, tool: Tool, call_id: str, execution: Execution) -> None:
        about = _about.get()
        if about is not None:
            if about.model_call_id is not None:
                self._call_ids[about.model_call_id] = call_id
            execution.model_call_id = about.model_call_id
            execution.retry_of = self._call_ids.get(about.retry_of or "")
            execution.fallback_for = self._call_ids.get(about.fallback_for or "")
        name = tool.definition.name
        known = self._tools.get(name)
        if known is not tool and (known is None or known.definition != tool.definition):
            self._tools[name] = tool
            logger.warning(
                "%s was wrapped after run %s started, so its definition is not on record. "
                "Wrap the tools first.",
                name,
                self.id,
            )

    def _note(self, make: Callable[[], Body]) -> None:
        try:
            body = make()
        except Exception as exc:  # noqa: BLE001 - a wrong token count must not stop the agent
            self._log.lose(exc)
        else:
            self._log.record(body)


class _OneCall:
    """One call: which call this is, for sub-agents, and the end of a run that is only this call."""

    __slots__ = ("_call", "_own", "_run", "_token")

    def __init__(self, run: Run, call: Invocation, own: bool) -> None:
        self._run, self._call, self._own = run, call, own

    def __enter__(self) -> tuple[Run, Invocation]:
        self._token = _call_id.set(self._call.call_id)
        return self._run, self._call

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        _reset(_call_id, self._token)
        if self._own:
            outcome, code = _outcome(error)
            self._run._log.end(outcome, f"one call outside a run {code}".strip())


def _tool_of(function: Any) -> Tool | None:
    """The definition that `function` already has: it is a Tool, or a wrapped tool or method."""
    if isinstance(function, Tool):
        return function
    mark = getattr(function, "__plotarmor__", None)
    mine = isinstance(mark, _Wrapped) and mark.wrapper is getattr(function, "__func__", function)
    return mark.tool if mine else None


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


def _new_id(kind: str) -> str:
    return f"{kind}-{uuid.uuid4().hex[:16]}"


def _new_run_id() -> str:
    return f"run-{uuid.uuid4().hex}"


# Imported when they are used: an agent that only records needs neither.


def _action_store(actions: ActionStore | StorePath) -> ActionStore:
    if not isinstance(actions, (str, os.PathLike)):
        return actions
    from plotarmor.shield import SqliteActionStore

    return SqliteActionStore(actions)


def _shield(actions: ActionStore, log: StoredRunLog) -> Layer:
    from plotarmor.shield import Shield

    return Shield(actions, log)


def _faults(plan: FaultPlan, log: StoredRunLog) -> Layer:
    from plotarmor.faults import FaultLayer

    return FaultLayer(plan, log)
