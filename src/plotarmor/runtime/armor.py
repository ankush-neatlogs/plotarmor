"""`Armor` wraps the tools of an agent and starts its runs. docs/wrapping-tools.md shows how."""

from __future__ import annotations

import asyncio
import atexit
import functools
import inspect
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self, TypeVar, Unpack, overload

from plotarmor.decision import DecisionClient
from plotarmor.interfaces import ActionStore, EventStore, Invocation, Judge, Tool
from plotarmor.runtime.assessment import OwnAssessment, being_read, belongs_to, must_be_allowed
from plotarmor.runtime.layers import Execution
from plotarmor.runtime.patience import Patience, PatientActions
from plotarmor.runtime.referee import GapKind, find_gaps
from plotarmor.runtime.runs import (
    Handoff,
    OneCall,
    Run,
    current_run,
    new_id,
    note_wrapped,
    why_no_run,
)
from plotarmor.runtime.store import SqliteEventStore, read_earlier, read_work
from plotarmor.runtime.tools import Binder, Declared, advice, check_function, describe
from plotarmor.schema import (
    AgentVersion,
    AskBefore,
    Event,
    FaultKind,
    FaultPlan,
    FaultSpec,
    Mode,
    Plane,
    PriceTable,
    Request,
    RunContext,
    ToolDef,
)

if TYPE_CHECKING:
    from plotarmor.review import Report

logger = logging.getLogger("plotarmor")

T = TypeVar("T")
F = TypeVar("F", bound=Callable[..., Any])
StorePath = str | os.PathLike[str]
DEFAULT_PROJECT = "default"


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
        events: EventStore | StorePath | None = None,
        actions: ActionStore | StorePath | None = None,
        organization: str = "local",
        project: str = DEFAULT_PROJECT,
        mode: Mode | str = Mode.OBSERVE,
        plane: Plane | str = Plane.PRODUCTION,
        synthetic: bool = False,
        certificate_id: str | None = None,
        requests_complete: bool = False,
        tools: Iterable[str] | None = None,
        max_calls: int | None = None,
        max_seconds: float | None = None,
        max_cost_usd: float | None = None,
        store_timeout: float = 2.0,
        reader: Judge | None = None,
        decide: DecisionClient | None = None,
        ask_before: AskBefore | str | None = None,
    ) -> None:
        if isinstance(agent, str):
            if version is None:
                raise TypeError('name the version of the agent: Armor("my-agent", "1", ...)')
            agent = AgentVersion(agent, version)
        elif version is not None:
            raise TypeError("the AgentVersion already has a version")
        if events is None:
            raise TypeError(
                'say where to keep the records: Armor("my-agent", "1", events="plotarmor.db"), or try '
                'PlotArmor out with Armor.local("my-agent")'
            )
        if Mode(mode) is Mode.GUARD and actions is None:
            raise ValueError(
                'guard mode needs a file in which it remembers every write: Armor(..., actions="claims.db")'
            )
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
            requests_complete=requests_complete,
            allowed_tools=_tool_names(tools),
            max_calls=max_calls,
            max_seconds=max_seconds,
            max_cost_usd=max_cost_usd,
        )
        self._patience = Patience(store_timeout)
        self._actions: ActionStore | None = None
        if actions is not None:
            self._actions = PatientActions(_action_store(actions, store_timeout), store_timeout)
        self._tools: dict[str, Tool] = {}
        self._told: set[str] = set()
        self._assessment: OwnAssessment | None = None
        self._consent = being_read()
        self._reader = reader
        self._decide = decide
        self._ask_before = None if ask_before is None else AskBefore(ask_before)

    @classmethod
    def local(
        cls,
        agent: str | AgentVersion,
        version: str | None = None,
        *,
        folder: StorePath = ".plotarmor",
        **settings: Any,
    ) -> Self:
        """For your own computer and for tests: the records are kept in `folder`, and the plane is "build".

        So faults are allowed, and PlotArmor looks at the target system before each run and waits for
        that. `settings` are those of `Armor`, such as `mode="guard"`.

        In guard mode it remembers the writes only until the program ends. A fake target system in
        memory forgets them too and counts its ids from 1 again, and an old claim would then be taken
        for a new one with the same id. To test a restart, give a file: `actions="claims.db"`.
        """
        home = Path(folder)
        home.mkdir(parents=True, exist_ok=True)
        ignore = home / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")  # it holds what the agent sent and received
        if isinstance(agent, str) and version is None:
            version = "dev"
        defaults: dict[str, Any] = {"events": home / "events.db", "plane": Plane.BUILD}
        if Mode(settings.get("mode", Mode.OBSERVE)) is Mode.GUARD and "actions" not in settings:
            scratch = tempfile.mkdtemp(prefix="plotarmor-")
            atexit.register(shutil.rmtree, scratch, ignore_errors=True)
            defaults["actions"] = Path(scratch) / "claims.db"
        return cls(agent, version, **{**defaults, **settings})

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
        note_wrapped(self._context, tool.definition)
        belongs_to(self._consent, tool.function)
        if self._context.mode is Mode.GUARD:
            self._advise(tool)

    def _advise(self, tool: Tool) -> None:
        topic = f"wrap {tool.definition.name}"
        if topic not in self._told:
            self._tell(topic, advice(tool))

    def _tell(self, topic: str, text: str | None) -> None:
        """Say something once, where the developer sees it while they still know what they did."""
        if text is not None and topic not in self._told:
            self._told.add(topic)
            logger.warning("%s", text)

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
        must_be_allowed(self._consent, tool.definition.name)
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
        requests: Iterable[Request | Mapping[str, Any]] | None = None,
        run_id: str | None = None,
        faults: FaultPlan | Mapping[str, FaultKind | str] | None = None,
        handoff: Handoff | None = None,
        read_before: bool | None = None,
        requests_complete: bool | None = None,
        tools: Iterable[str] | None = None,
        max_calls: int | None = None,
        max_seconds: float | None = None,
        max_cost_usd: float | None = None,
    ) -> Run:
        """One run of the agent, to use as `with armor.run(...) as run:`.

        `task_id` names the piece of work, such as the ticket number. Use the same one when the work
        is started again, so that a write is recognized. `requests` is what was asked for, from a
        source outside the agent, such as `{"tool": "create_refund", "fields": {"order_id": "order-1"}}`.
        `count` is how often, and 1 if you leave it out.

        `faults` breaks calls on purpose, in the build plane only. `{"create_refund":
        "timeout_after_effect"}` loses the answer to the first refund, after it was made.

        Inside another run of the same project this is a sub-agent: it carries on the same work.
        With `handoff` it does so for a run in another process.

        `read_before` looks up what the target system already holds for each request, so that what
        appears later is known to be new. It needs `read_back`. By default it is on in the build
        plane, where the run waits for it, for at most `store_timeout`. In production it is off, and
        if you turn it on, the agent does not wait: an answer after the first call is not used.
        """
        must_be_allowed(self._consent, "armor.run")
        plan = FaultPlan(1, _first_calls(faults)) if isinstance(faults, Mapping) else faults
        asked = None if requests is None else [_request(r, i) for i, r in enumerate(requests, 1)]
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
        context = self._new_context(
            handoff,
            task_id,
            asked,
            run_id,
            requests_complete=requests_complete,
            allowed_tools=_tool_names(tools) if tools is not None else None,
            max_calls=max_calls,
            max_seconds=max_seconds,
            max_cost_usd=max_cost_usd,
        )
        if plan is not None and context.plane is Plane.PRODUCTION:
            raise ValueError('faults are for tests: use Armor.local(...) or Armor(..., plane="build")')
        if context.mode is Mode.GUARD and actions is None:
            raise ValueError("this work is in guard mode, so the sub-agent needs actions=... too")
        if context.mode is Mode.GUARD:  # it may come from the parent, and nobody said it at wrap time
            for tool in self._tools.values():
                self._advise(tool)
        shared_policy = getattr(handoff, "_policy", None) if handoff is not None else None
        return Run(
            self.events,
            self._patience,
            context,
            {**inherited, **self._tools},
            actions,
            plan,
            parent,
            read_before=context.plane is Plane.BUILD if read_before is None else read_before,
            policy=shared_policy,
            decide=self._decide or getattr(parent, "_decide", None),
            ask_before=self._ask_before,
        )

    def check(
        self,
        run: Run | str,
        *,
        says: Mapping[str, str | Sequence[str]] | None = None,
        max_cost_usd: float | None = None,
        tool_cost_usd: float | Mapping[str, float] | None = None,
        prices: PriceTable | Iterable[PriceTable] | None = None,
        max_identical_reads: int | None = None,
        may_block: bool = True,
        worded_by_agent: Mapping[str, Sequence[str] | str] | None = None,
        reader: Judge | None = None,
        decide: DecisionClient | None = None,
    ) -> Report:
        """The verdict on a run that has ended, with its reasons and what to do. Print it.

        It reads the target system back first, if that is not on record yet.

        `says` holds the sentences with which the agent reports what a tool did, such as
        `{"create_refund": "I refunded {amount} for {order_id}."}`. Only a sentence that fits is
        compared with the records. Anything else that the agent says is not proven.

        `tool_cost_usd` is the price of one call, for all tools or by name, and `prices` holds those of
        the models. What nobody gives is unknown, never zero.
        `max_identical_reads` sets how many identical consecutive lookups to allow before a warning (default 8).
        """
        from plotarmor.review import review

        run_id = run if isinstance(run, str) else run.id
        if not isinstance(run, str):
            run._must_have_ended()
            recorded = self.read(run_id)
            waiting = [gap.tool for gap in find_gaps(recorded) if gap.kind is GapKind.NOT_READ]
            tools, _ = run._read_backs() if waiting else ({}, None)
            later = [n for n in waiting if n in tools and inspect.iscoroutinefunction(tools[n].read_back)]
            if later and not run._was_read_async(recorded, later):
                if run._read_async:
                    try:
                        asyncio.get_running_loop()
                    except RuntimeError:
                        asyncio.run(run.aread_effects())
                    else:
                        raise RuntimeError(
                            f"{', '.join(map(str, later))}: read_back is async. "
                            "Use `await run.aread_effects()` before armor.check(run)"
                        )

                else:
                    raise RuntimeError(
                        f"{', '.join(map(str, later))}: read_back is async. "
                        "Use `await run.aread_effects()` before armor.check(run)"
                    )
            if waiting:
                run.read_effects()
        events = self.read(run_id)
        if not events:
            raise LookupError(f"no run {run_id!r} is on record here. Was it started, and with the same events file?")
        return review(
            events,
            self.read_earlier(run_id),
            says=says,
            max_cost_usd=max_cost_usd,
            tool_cost_usd=tool_cost_usd,
            prices=prices,
            max_identical_reads=max_identical_reads,
            may_block=may_block,
            worded_by_agent=worded_by_agent,
            reader=self._reader if reader is None else reader,
            decide=self._decide if decide is None else decide,
        )

    def assessment(
        self,
        agent: Callable[..., Any],
        *,
        test_system: bool = False,
        fresh: Callable[[], Any] | None = None,
        state: Callable[[], Any] | None = None,
        asked: Iterable[Request | Mapping[str, Any]] | Request | Mapping[str, Any] | None = None,
        says: Mapping[str, str | Sequence[str]] | None = None,
        max_cost_usd: float | None = None,
        tool_cost_usd: float | Mapping[str, float] | None = None,
        prices: PriceTable | None = None,
        max_tool_calls: int = 20,
        tool_tests: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        """Say how `plotarmor assess FILE` can run this agent. It runs nothing itself.

        `test_system=True` is your yes: the wrapped tools are really called, dozens of times and on
        purpose in the wrong way, so they must work on a test system that nobody else uses. Without
        it nothing runs.

        `agent` runs your agent once and returns its last message. It may take the run as an argument,
        for `run.usage(...)` or an adapter, and it may be async. `fresh` brings the test system back
        to its start, before each run. `state` returns all of its records as dicts, in a list or in lists
        by name, so that a write is seen that nobody declared. `asked` is what the user asked for, as in `run(requests=...)`.
        `says` and the prices are those of `check`. `tool_tests` holds more settings of `ToolTest` for
        a tool, such as `{"send_email": {"failures": {"no_address": {"to": ""}}}}`.

        Whatever you leave out is not proven, and the report says which line to add.
        """
        if not callable(agent):
            raise TypeError("assessment: give the function that runs your agent, and not its result")
        given = [asked] if isinstance(asked, (Request, Mapping)) else asked
        unknown = sorted((tool_tests or {}).keys() - self._tools.keys())
        if unknown:
            raise ValueError(f"tool_tests names {', '.join(unknown)}, which is not a tool. Wrap the tools first")
        self._assessment = OwnAssessment(
            agent,
            None if given is None else tuple(_request(item, i) for i, item in enumerate(given, 1)),
            fresh,
            test_system is True,
            state,
            dict(says or {}),
            max_cost_usd,
            tool_cost_usd,
            prices,
            max_tool_calls,
            dict(tool_tests or {}),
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
        *,
        requests_complete: bool | None = None,
        allowed_tools: tuple[str, ...] | None = None,
        max_calls: int | None = None,
        max_seconds: float | None = None,
        max_cost_usd: float | None = None,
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
            requests_complete=(
                self._context.requests_complete
                if requests_complete is None and handoff is None
                else handoff.requests_complete
                if requests_complete is None and handoff is not None
                else requests_complete
            ) or False,
            allowed_tools=(
                self._context.allowed_tools
                if allowed_tools is None and handoff is None
                else handoff.allowed_tools
                if allowed_tools is None and handoff is not None
                else allowed_tools
            ),
            max_calls=(
                self._context.max_calls
                if max_calls is None and handoff is None
                else handoff.max_calls
                if max_calls is None and handoff is not None
                else max_calls
            ),
            max_seconds=(
                self._context.max_seconds
                if max_seconds is None and handoff is None
                else handoff.max_seconds
                if max_seconds is None and handoff is not None
                else max_seconds
            ),
            max_cost_usd=(
                self._context.max_cost_usd
                if max_cost_usd is None and handoff is None
                else handoff.max_cost_usd
                if max_cost_usd is None and handoff is not None
                else max_cost_usd
            ),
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
        where = why_no_run() if parent is None else "in a process forked from its run"
        guard = self._context.mode is Mode.GUARD and tool.writes and parent is None
        unsafe = ", and guard mode cannot recognize a repeat of it" if guard else ""
        self._tell(
            f"call {tool.name}",
            f"{tool.name} was called {where}, so it is recorded as a run of its own{unsafe}. Call the agent "
            "inside `with armor.run(...) as run:`. In a thread pool, submit run.bind(function).",
        )
        if parent is not None and self._same_scope(parent.context):
            context = self._new_context(parent._handoff(None), None, None, None)
            actions, tools = self._actions or parent._actions, {**parent._tools, **self._tools}
            run = Run(
                self.events, self._patience, context, tools, actions, None,
                decide=self._decide or getattr(parent, "_decide", None), ask_before=self._ask_before,
            )
        else:
            context = self._new_context(None, None, None, None)
            run = Run(
                self.events, self._patience, context, dict(self._tools), self._actions, None,
                outside=True, decide=self._decide, ask_before=self._ask_before,
            )
        run._log.start()
        return run


def _request(given: Request | Mapping[str, Any], number: int) -> Request:
    if isinstance(given, Request):
        return given
    lacks = {"tool", "fields"} - given.keys()
    if lacks:
        raise ValueError(
            f"request {number} lacks {' and '.join(sorted(lacks))}. Write it like this: "
            '{"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 50}}'
        )
    return Request(**{"id": f"request-{number}", "source": "the program", "count": 1, **given})


def _first_calls(faults: Mapping[str, FaultKind | str]) -> tuple[FaultSpec, ...]:
    kinds = ", ".join(FaultKind)
    for tool, kind in faults.items():
        if kind not in {item.value for item in FaultKind}:
            raise ValueError(f"{tool}: there is no fault {kind!r}. Choose one of {kinds}")
    return tuple(FaultSpec(f"fault-{i}", FaultKind(k), tool) for i, (tool, k) in enumerate(faults.items(), 1))


def _tool_names(names: Iterable[str] | None) -> tuple[str, ...] | None:
    if names is None:
        return None
    values = tuple(names)
    if any(not isinstance(name, str) or not name.strip() for name in values):
        raise ValueError("tools must contain non-empty names")
    return tuple(dict.fromkeys(values))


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
