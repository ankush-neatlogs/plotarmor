"""`Armor` wraps the tools of an agent and starts its runs. docs/wrapping-tools.md shows how."""

from __future__ import annotations

import functools
import inspect
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar, Unpack, overload

from plotarmor.interfaces import ActionStore, EventStore, Invocation, Tool
from plotarmor.runtime.layers import Execution
from plotarmor.runtime.patience import Patience, PatientActions
from plotarmor.runtime.runs import Handoff, OneCall, Run, current_run, new_id, why_no_run
from plotarmor.runtime.store import SqliteEventStore, read_earlier, read_work
from plotarmor.runtime.tools import Binder, Declared, check_function, describe
from plotarmor.schema import AgentVersion, Event, FaultPlan, Mode, Plane, Request, RunContext, ToolDef

logger = logging.getLogger("plotarmor")

T = TypeVar("T")
F = TypeVar("F", bound=Callable[..., Any])
StorePath = str | os.PathLike[str]


@dataclass(frozen=True, slots=True)
class _Wrapped:
    """Marks a wrapped tool. A decorator around it copies the mark, so it says whose it is."""

    tool: Tool
    wrapper: Callable[..., Any]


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
        self.events: EventStore = (
            SqliteEventStore(events) if isinstance(events, (str, os.PathLike)) else events
        )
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
        self._actions: ActionStore | None = None
        if actions is not None:
            self._actions = PatientActions(_action_store(actions, store_timeout), store_timeout)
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

            def wrapper(*args: Any, **kwargs: Any) -> Any:  # type: ignore[misc]
                with self._prepare(tool, binder, args, kwargs) as (run, call):
                    return run._chain.call(call)

        functools.update_wrapper(wrapper, function)
        if not hasattr(function, "__name__"):  # a partial
            wrapper.__name__ = wrapper.__qualname__ = tool.definition.name
        wrapper.__plotarmor__ = _Wrapped(tool, wrapper)  # type: ignore[attr-defined]
        return wrapper

    def _prepare(self, tool: Tool, binder: Binder, args: tuple[Any, ...], kwargs: dict[str, Any]) -> OneCall:
        run = current_run()
        own = run is None or run._pid != os.getpid()
        if own:
            run = self._run_for_one_call(tool.definition, run)
        assert run is not None
        execution = Execution(tool.function, args, kwargs)
        call_id = new_id("call")
        try:
            arguments = binder.bind(args, kwargs)
            run._announce(tool, call_id, execution)
        except Exception as exc:  # noqa: BLE001 - the call must go on
            run._log.lose(exc)
            arguments = dict(kwargs)
        return OneCall(run, Invocation(run.context, tool, call_id, arguments, execution), own)

    # --- Runs ----------------------------------------------------------------------------------

    def run(
        self,
        *,
        task_id: str | None = None,
        requests: Iterable[Request] | None = None,
        run_id: str | None = None,
        faults: FaultPlan | None = None,
        handoff: Handoff | None = None,
        read_before: bool | None = None,
    ) -> Run:
        """One run of the agent, to use as `with armor.run(...) as run:`.

        `task_id` names the piece of work, such as the ticket number. Use the same one when the work
        is started again, so that a write is recognized. `requests` is what was asked for, from a
        source outside the agent.

        Inside another run of the same project this is a sub-agent: it carries on the same work.
        With `handoff` it does so for a run in another process.

        `read_before` looks up what the target system already holds for each request, so that what
        appears later is known to be new. It needs `read_back`. By default it is on in the build
        plane, where the run waits for it, for at most `store_timeout`. In production it is off, and
        if you turn it on, the agent does not wait: an answer after the first call is not used.
        """
        parent = current_run()
        actions: ActionStore | None = self._actions
        inherited: dict[str, Tool] = {}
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
        return Run(
            self.events,
            self._patience,
            context,
            {**inherited, **self._tools},
            actions,
            faults,
            parent,
            read_before=context.plane is Plane.BUILD if read_before is None else read_before,
        )

    def read(self, run_id: str) -> list[Event]:
        """The stored events of a run and of its sub-agents."""
        return list(read_work(self.events, self._context.org_id, self._context.project_id, run_id))

    def read_earlier(self, run_id: str) -> list[Event]:
        """The events of other runs that made a write which this run was answered with, such as the
        run before a restart. Give them to `to_run` as `earlier`."""
        return list(read_earlier(self.events, self.read(run_id)))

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
            handoff.run_id if handoff else new_id("run") if run_id is None else run_id,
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
            where = why_no_run() if parent is None else "in a process forked from its run"
            logger.warning(
                "%s was called %s, so it is recorded as a run of its own. "
                "In a thread pool, submit run.bind(function).",
                tool.name,
                where,
            )
        if parent is not None and self._same_scope(parent.context):
            context = self._new_context(parent._handoff(None), None, None, None)
            actions, tools = self._actions or parent._actions, {**parent._tools, **self._tools}
            run = Run(self.events, self._patience, context, tools, actions, None)
        else:
            context = self._new_context(None, None, None, None)
            run = Run(
                self.events, self._patience, context, dict(self._tools), self._actions, None, outside=True
            )
        run._log.start()
        return run


def _tool_of(function: Any) -> Tool | None:
    """The definition that `function` already has: it is a Tool, or a wrapped tool or method."""
    if isinstance(function, Tool):
        return function
    mark = getattr(function, "__plotarmor__", None)
    if isinstance(mark, _Wrapped) and mark.wrapper is getattr(function, "__func__", function):
        return mark.tool
    return None


# Imported when it is used: an agent that only records does not need it.


def _action_store(actions: ActionStore | StorePath, seconds: float) -> ActionStore:
    if not isinstance(actions, (str, os.PathLike)):
        return actions
    from plotarmor.shield import SqliteActionStore

    # It gives up first, and so can say what it was waiting for.
    return SqliteActionStore(actions, busy_seconds=seconds * 0.75)
