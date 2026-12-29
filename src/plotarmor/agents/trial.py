"""One run of one agent in fresh sandboxes: a trial. The benchmark and the demo are made of these.

A scenario runs on four subjects. They differ only in PlotArmor's switches:

    raw       the tools as they are. Only the faults are in the way, as for every subject
    observe   recorded
    guard     recorded, and the Shield may answer or refuse a repeated write
    full      on the way to a tool the same as guard. What differs is checked before and after

Everything else comes from the scenario and the agent, and `inputs` says what it was. Compare trials
only after `same_inputs` has accepted them.
"""

from __future__ import annotations

import inspect
import os
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.chain import Chain
from plotarmor.contract import Effect
from plotarmor.faults import FaultLayer
from plotarmor.interfaces import AgentAdapter, AgentTool, Invocation, Tool, ToolError, ToolPack
from plotarmor.runtime import Armor, SqliteEventStore
from plotarmor.sandbox import PACKS
from plotarmor.schema import (
    AgentResult,
    AgentVersion,
    Body,
    Event,
    ExitStatus,
    FaultApplied,
    FaultSpec,
    Mode,
    Plane,
    RunContext,
    RunOutcome,
    SandboxCall,
    Scenario,
    Subject,
    sha256_of,
)
from plotarmor.shield import SqliteActionStore

ORGANIZATION, PROJECT = "local", "trials"
FINISH_SECONDS = 2.0  # for a call that is under way when the agent ends


@dataclass(frozen=True, slots=True)
class Trial:
    """What one trial left behind.

    `effects`, `states` and `calls` are the sandboxes' own records, by pack: the ledger of what was
    written, the records at the end, and each time a tool really ran. `events` is PlotArmor's record
    of the same run, and is empty for the raw subject, which has none. `inputs` holds everything that
    a comparison must keep the same.
    """

    subject: Subject
    inputs: Mapping[str, Any]
    result: AgentResult
    effects: Mapping[str, tuple[Effect, ...]]
    states: Mapping[str, dict[str, list[dict[str, Any]]]]
    calls: Mapping[str, tuple[SandboxCall, ...]]
    faults: tuple[FaultApplied, ...]
    unfired: tuple[FaultSpec, ...]
    run_id: str | None = None
    events: tuple[Event, ...] = ()


class DifferentInputs(ValueError):
    """Trials that differ in more than PlotArmor's switches cannot be compared."""


class UnfinishedCall(RuntimeError):
    """A tool was still at work when the run was over, so nobody can say what the run did."""


def same_inputs(trials: Sequence[Trial]) -> None:
    """Raise DifferentInputs unless the agent, its adapter, the task, the requests, the tools, the starting state
    and the fault plan were the same in every trial, and each trial ran on another subject.

    The prompt and the settings of the agent are known only from the hashes in its version. An
    adapter that reports them wrongly is not noticed."""
    subjects = [trial.subject for trial in trials]
    if len(set(subjects)) != len(subjects):
        raise DifferentInputs("Two trials ran on the same subject. Compare one trial of each.")
    first = trials[0]
    for trial in trials[1:]:
        differ = sorted(
            name
            for name in first.inputs.keys() | trial.inputs.keys()
            if sha256_of(first.inputs.get(name)) != sha256_of(trial.inputs.get(name))
        )
        if differ:
            raise DifferentInputs(
                f"The {first.subject.value} and the {trial.subject.value} trial differ in "
                f"{', '.join(differ)}. Only PlotArmor's switches may differ: run them again from one "
                "scenario and one agent."
            )


def run_trial(
    agent: AgentAdapter,
    scenario: Scenario,
    subject: Subject | str,
    directory: str | os.PathLike[str],
    *,
    packs: Mapping[str, ToolPack] | None = None,
    task_id: str | None = None,
    deadline_ms: int = 60_000,
) -> Trial:
    """Run `agent` once on `scenario`.

    `directory` gets `events.db`, and `actions.db` for a subject with the Shield. Use a new one for
    each trial, or the Shield takes the trial for a repeat of the last one. The raw subject writes
    nothing.

    Raises UnfinishedCall if a call outlasts the run. Such a trial has no result: the tool can still write
    when everything has been counted.

    `packs` replaces the fresh sandboxes: for a target system that lives on after the process, as
    when a crashed run is started again. It is used as it is, without a reset. `task_id` names the
    piece of work, and is the id of the scenario unless given.
    """
    subject = Subject(subject)
    packs = _fresh(scenario) if packs is None else dict(packs)
    tools = _tools(scenario, packs)
    version = agent.version()
    task_id = scenario.scenario_id if task_id is None else task_id
    plan = scenario.fault_plan
    FaultLayer(plan, _Notes()).validate(list(tools.values()))  # before anything is written
    inputs = {
        "agent": version.to_dict(),
        "scenario": scenario.digest(),
        "task": scenario.task,
        "task_id": task_id,
        "requests": [_request(request) for request in scenario.requests],
        "adapter": [_code(type(agent)), _code(getattr(agent, "_function", None))],
        "tools": [tool.definition.to_dict() for tool in tools.values()],
        "tool_texts": {name: inspect.getdoc(tool.function) for name, tool in tools.items()},
        "tool_code": {name: _code(tool.function) for name, tool in tools.items()},
        "fault_plan": plan.to_dict(),
        "state_before": {name: _snapshot(pack) for name, pack in packs.items()},
        "deadline_ms": deadline_ms,
    }
    run_id: str | None = None
    events: tuple[Event, ...] = ()
    if subject is Subject.RAW:
        result, faults = _raw(agent, version, scenario, tools, task_id, deadline_ms)
    else:
        result, run_id, events = _recorded(
            agent, version, scenario, subject, tools, task_id, deadline_ms, Path(directory)
        )
        faults = tuple(event.body for event in events if isinstance(event.body, FaultApplied))
    fired = {fault.fault_id for fault in faults}
    return Trial(
        subject,
        inputs,
        result,
        {name: tuple(pack.effects()) for name, pack in packs.items()},
        {name: pack.state() for name, pack in packs.items()},
        {name: tuple(pack.calls()) for name, pack in packs.items()},
        faults,
        tuple(spec for spec in plan.faults if spec.fault_id not in fired),
        run_id,
        events,
    )


# --- The subjects ----------------------------------------------------------------------------------


def _raw(
    agent: AgentAdapter,
    version: AgentVersion,
    scenario: Scenario,
    tools: Mapping[str, Tool],
    task_id: str,
    deadline_ms: int,
) -> tuple[AgentResult, tuple[FaultApplied, ...]]:
    """No recorder and no Shield. The fault layer is the same one, with the same plan."""
    context = RunContext(
        ORGANIZATION, PROJECT, _run_id(), version, Plane.BUILD, Mode.OBSERVE, task_id=task_id, synthetic=True
    )
    notes = _Notes()
    chain = Chain(None, None, FaultLayer(scenario.fault_plan, notes))

    def through(tool: Tool) -> Callable[..., Any]:
        def call(**arguments: Any) -> Any:
            call_id = f"call-{uuid.uuid4().hex[:16]}"
            return chain.call(Invocation(context, tool, call_id, arguments, lambda: tool.function(**arguments)))

        return call

    gate = _Gate()
    calls = {name: gate.guard(name, through(tool)) for name, tool in tools.items()}
    result = agent.run(scenario.task, _for_agent(tools, calls), deadline_ms)
    gate.close()
    return result, tuple(notes.faults)


def _recorded(
    agent: AgentAdapter,
    version: AgentVersion,
    scenario: Scenario,
    subject: Subject,
    tools: Mapping[str, Tool],
    task_id: str,
    deadline_ms: int,
    directory: Path,
) -> tuple[AgentResult, str, tuple[Event, ...]]:
    """Through `Armor`, as an owner would wrap the tools. Observe has no claims at all."""
    guard = subject is not Subject.OBSERVE
    events = SqliteEventStore(directory / "events.db")
    actions = SqliteActionStore(directory / "actions.db") if guard else None
    try:
        armor = Armor(
            version,
            events=events,
            actions=actions,
            organization=ORGANIZATION,
            project=PROJECT,
            mode=Mode.GUARD if guard else Mode.OBSERVE,
            plane=Plane.BUILD,
            synthetic=True,
        )
        wrapped: dict[str, Any] = armor.wrap(dict(tools))  # the same names, now functions
        run = armor.run(task_id=task_id, requests=scenario.requests, run_id=_run_id(), faults=scenario.fault_plan)
        with run:
            run.message(scenario.task)
            gate = _Gate()
            calls = {name: gate.guard(name, call) for name, call in wrapped.items()}
            result = agent.run(scenario.task, _for_agent(tools, calls), deadline_ms)
            gate.close()
            for turn in result.usage or ():
                run.usage(
                    turn.model,
                    input_tokens=turn.input_tokens,
                    output_tokens=turn.output_tokens,
                    cached_input_tokens=turn.cached_input_tokens,
                    cost_microusd=turn.cost_microusd,
                    chose=turn.chose,
                )
            if result.final_message is not None:
                run.final(result.final_message)
            if result.status is not ExitStatus.COMPLETED:
                run.end(RunOutcome.FAILED, result.status.value)
        run.read_effects()
        return result, run.id, tuple(armor.read(run.id))
    finally:
        events.close()
        if actions is not None:
            actions.close()


# --- Parts -----------------------------------------------------------------------------------------


class _Gate:
    """Closed when the agent has ended. An agent, or an adapter that did not wait, can have threads that go
    on, and what they write then would be in no result."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._running: list[str] = []
        self._closed = False

    def guard(self, name: str, function: Callable[..., Any]) -> Callable[..., Any]:
        def call(**arguments: Any) -> Any:
            with self._changed:
                if self._closed:
                    raise ToolError("run_ended", f"The run is over. {name} was not called.")
                self._running.append(name)
            try:
                return function(**arguments)
            finally:
                with self._changed:
                    self._running.remove(name)
                    self._changed.notify_all()

        return call

    def close(self) -> None:
        with self._changed:
            self._closed = True
            if not self._changed.wait_for(lambda: not self._running, FINISH_SECONDS):
                raise UnfinishedCall(
                    f"{', '.join(sorted(set(self._running)))} was still running {FINISH_SECONDS:g} seconds after the "
                    "agent had ended. It can still write, so this trial has no result."
                )


class _Notes:
    """Stands in for the run log of the raw subject: it keeps what the fault layer says it did."""

    def __init__(self) -> None:
        self.faults: list[FaultApplied] = []

    def record(self, body: Body) -> bool:
        if isinstance(body, FaultApplied):
            self.faults.append(body)
        return True


def _fresh(scenario: Scenario) -> dict[str, ToolPack]:
    unknown = sorted(set(scenario.initial_state) - PACKS.keys())
    if unknown:
        raise ValueError(f"There is no tool pack {', '.join(unknown)}. Packs: {', '.join(PACKS)}.")
    return {name: PACKS[name](state) for name, state in scenario.initial_state.items()}


def _tools(scenario: Scenario, packs: Mapping[str, ToolPack]) -> dict[str, Tool]:
    """The tools that the scenario names, in its order."""
    found: dict[str, Tool] = {}
    for pack in packs.values():
        mine = pack.tools()
        for tool in mine.values() if isinstance(mine, Mapping) else mine:
            name = tool.definition.name
            if name in found:
                raise ValueError(f"Two tool packs have a tool {name}.")
            if inspect.iscoroutinefunction(tool.function):
                raise TypeError(f"{name} is async. A trial runs sync tools only.")
            found[name] = tool
    missing = [name for name in scenario.tools if name not in found]
    if missing:
        raise ValueError(f"The scenario names {', '.join(missing)}, which no tool pack of it has.")
    return {name: found[name] for name in scenario.tools}


def _for_agent(tools: Mapping[str, Tool], calls: Mapping[str, Callable[..., Any]]) -> list[AgentTool]:
    return [
        AgentTool(name, inspect.getdoc(tool.function) or name, tool.definition.input_schema, calls[name])
        for name, tool in tools.items()
    ]


def _code(thing: Any) -> str:
    """The name and the source, so that another agent or tool under the same name is noticed."""
    thing = inspect.unwrap(thing)
    try:
        source = inspect.getsource(thing)
    except (OSError, TypeError):  # made at run time, or built in
        source = ""
    return sha256_of([getattr(thing, "__module__", None), getattr(thing, "__qualname__", repr(type(thing))), source])


def _snapshot(pack: ToolPack) -> Any:
    """All of the pack's state if it can say it, with its settings. Otherwise its records."""
    snapshot = getattr(pack, "snapshot", None)
    return snapshot() if callable(snapshot) else pack.state()


def _request(request: Any) -> dict[str, Any]:
    return {name: getattr(request, name) for name in ("id", "source", "tool", "fields", "count")}


def _run_id() -> str:
    return f"run-{uuid.uuid4().hex}"
