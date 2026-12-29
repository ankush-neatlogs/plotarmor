"""One trial of the benchmark: a clean world, one agent, one subject, and the ledger that it leaves.

`agents.run_trial` runs the agent. This module adds what the graders need and must not get from
PlotArmor: the state of the fake systems before and after, their own logs, and a note of every call
as the agent made it. That note is taken between the agent and whatever wraps the tools, in the same
way on every subject, so the difference between it and a pack's own log is what was in between.
The same place stops an agent that is past the scenario's call limit.

A trial never raises. Whatever breaks in the benchmark itself is written into the ledger as a
`crash`, and the graders then call the trial invalid.
"""

from __future__ import annotations

import json
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from plotarmor import receipts, toolcert
from plotarmor.agents import run_trial
from plotarmor.agents.trial import ORGANIZATION, PROJECT, trial_inputs
from plotarmor.bench import sandbox_tools
from plotarmor.bench.environment import Environment, World, Wrap, environment, packs_of
from plotarmor.contract import Status
from plotarmor.interfaces import AgentAdapter, AgentTool, error_code
from plotarmor.runtime import to_run
from plotarmor.schema import (
    AgentResult,
    AgentVersion,
    Event,
    ExitStatus,
    PriceTable,
    RunEnded,
    RunOutcome,
    Scenario,
    Subject,
    sha256_of,
)

Entry = dict[str, Any]
GRACE_MS = 5_000  # how long a trial may run past the agent's deadline before it is given up
# Errors that reach the agent through a tool call and are the benchmark's own: a fault plan that
# cannot be applied, and a fake system that tried to use the network.
OWN_ERRORS = ("FaultPlanError", "NetworkUsed")


@dataclass(frozen=True, slots=True)
class Done:
    """What one trial left. `inputs` holds the hash of everything that a comparison must keep the
    same, by name. `events` is PlotArmor's own record, for the bundle: no grader reads it."""

    scenario: Scenario
    subject: Subject
    agent: AgentVersion
    repeat: int
    ledger: tuple[Entry, ...]
    inputs: Mapping[str, str]
    environment: Environment | None
    events: tuple[Entry, ...] = ()
    faults: tuple[Entry, ...] = ()
    unfired: tuple[str, ...] = ()
    transcript: tuple[Entry, ...] | None = None
    crashed: str | None = None  # the step at which the benchmark failed
    plotarmor: Entry | None = None


@dataclass
class _Parts:
    """What a trial has gathered so far. A crash keeps whatever is here."""

    world: World | None = None
    tap: Tap | None = None
    result: AgentResult | None = None
    elapsed_ms: int | None = None
    trial_inputs: Mapping[str, Any] = field(default_factory=dict)
    events: tuple[Entry, ...] = ()
    faults: tuple[Entry, ...] = ()
    unfired: tuple[str, ...] = ()
    step: str = "build"
    error: str | None = None
    trace: str | None = None
    plotarmor: Entry | None = None


def _test_tools(scenario: Scenario) -> list[toolcert.ToolCertResult]:
    """The same disposable test systems as assess, one per tool. No access to the trial world."""
    tests = {
        test.tool.definition.name: test for pack in scenario.initial_state for test in sandbox_tools.sandbox_tests(pack)
    }
    tested: list[toolcert.ToolCertResult] = []
    for name in scenario.tools:
        if name in tests:
            result = toolcert.certify(tests[name])
            result.verify()
            tested.append(result)
    return tested


def admission(results: Sequence[toolcert.ToolCertResult], tools_sha256: str) -> Status:
    """Require a successful sandbox test for every definition, in the order offered to the agent."""
    if not results or sha256_of([result.tool.to_dict() for result in results]) != tools_sha256:
        return Status.NOT_ASSESSED
    for result in results:
        if not result.certified or result.environment != "sandbox" or not result.events:
            return Status.NOT_ASSESSED
        end = result.events[-1].body
        if not isinstance(end, RunEnded) or end.outcome is not RunOutcome.COMPLETED or end.lost_events:
            return Status.NOT_ASSESSED
        if any(
            event.seq != i or (event.org_id, event.project_id, event.run_id) != (ORGANIZATION, PROJECT, result.run_id)
            for i, event in enumerate(result.events, 1)
        ):
            return Status.NOT_ASSESSED
    return Status.MET


def receipt_evidence(scenario: Scenario, events: Sequence[Event]) -> Entry:
    """Use the final message and the read-back on record, never the benchmark ledger."""
    run = to_run(events, claim_types=[claim.type for claim in scenario.required_claims])
    checked = receipts.check_message(run, events, receipts.DEFAULT_RULES)
    return {"check": checked.check.to_dict(), "claims": [claim.to_dict() for claim in checked.receipts]}


def run_one(
    scenario: Scenario,
    agent: AgentAdapter,
    subject: Subject | str,
    directory: str | Path,
    *,
    prices: PriceTable | None = None,
    repeat: int = 1,
    deadline_ms: int = 30_000,
    wrap: Wrap | None = None,
    clock: Callable[[], float] = time.perf_counter,
    without_admission: bool = False,
) -> Done:
    """Run `agent` once on `scenario`, in a new world, and return the ledger.

    `directory` must be new for every trial. `prices` turns the model turns into a cost; a model that
    it does not list has an unknown cost. `wrap` plants a layer around every tool, for tests of the
    graders.

    `without_admission` lets guard and full run a tool that ToolCert did not admit. That is not what
    the product does, and no run of the benchmark sets it: it is for tests of the graders and of the
    Shield, and for an unpaid view of the Shield alone. ToolCert still tests the tools, and the
    product evidence of the trial says what it found and that the trial ran all the same.
    """
    subject = Subject(subject)
    parts = _Parts()
    version = agent.version()

    def work() -> None:
        try:
            parts.world = World(scenario, wrap)
            parts.tap = Tap(agent, parts.world, scenario.max_calls)
            task_id = f"{scenario.scenario_id}/v{scenario.version}/{version.name}/{repeat}"
            packs = packs_of(parts.world)
            if subject in (Subject.GUARD, Subject.FULL):
                parts.step = "prepare"
                available = parts.world.tools()
                tools = {name: available[name][1] for name in scenario.tools}
                definitions = sha256_of([tool.definition.to_dict() for tool in tools.values()])
                try:
                    tested = _test_tools(scenario)
                except Exception:  # noqa: BLE001 - a test that cannot run proves nothing
                    tested = []
                status = admission(tested, definitions)
                parts.plotarmor = {
                    "run_id": None,
                    "admission": status.value,
                    "toolcert": [r.to_dict() for r in tested],
                    "receipts": None,
                }
                if without_admission:
                    parts.plotarmor["without_admission"] = True
                elif status is not Status.MET:
                    parts.trial_inputs = trial_inputs(parts.tap, version, scenario, tools, packs, task_id, deadline_ms)
                    parts.unfired = tuple(spec.fault_id for spec in scenario.fault_plan.faults)
                    parts.error = "The trial could not start. Check the separate product evidence."
                    return
            parts.step = "run"
            started = clock()
            trial = run_trial(
                parts.tap,
                scenario,
                subject,
                directory,
                packs=packs,
                task_id=task_id,
                deadline_ms=deadline_ms,
            )
            parts.elapsed_ms = max(0, round((clock() - started) * 1000))
            parts.step = "record"
            parts.result = trial.result
            parts.trial_inputs = trial.inputs
            parts.events = tuple(event.to_dict() for event in trial.events)
            parts.faults = tuple(fault.to_dict() for fault in trial.faults)
            parts.unfired = tuple(spec.fault_id for spec in trial.unfired)
            if parts.plotarmor is not None:
                parts.plotarmor["run_id"] = trial.run_id
                if subject is Subject.FULL:
                    try:
                        parts.plotarmor["receipts"] = receipt_evidence(scenario, trial.events)
                    except Exception:  # noqa: BLE001 - product errors must not enter the ledger or grades
                        parts.error = "The trial record is incomplete. Check the separate product evidence."
                        return
            if parts.world.network_attempts:
                raise RuntimeError(f"A fake system tried to use the network: {', '.join(parts.world.network_attempts)}.")
            mine = [note["error"] for note in parts.tap.calls if note["error"] and note["error"]["type"] in OWN_ERRORS]
            if mine:
                # The agent took it for an error of the tool, and it was an error of the benchmark.
                raise RuntimeError(f"{mine[0]['type']}: {mine[0]['message']}")
            if broken := getattr(agent, "broken", None):
                # Such as a provider that failed. That is no failure of the agent under test.
                raise RuntimeError(str(broken))
            parts.step = "done"
        except Exception as error:  # noqa: BLE001 - a failure of the benchmark is a result, and the next trial runs
            parts.error = f"{type(error).__name__}: {error}"
            parts.trace = traceback.format_exc(limit=6)

    # On its own thread, so that a tool which never returns cannot hold up the whole benchmark.
    worker = threading.Thread(target=work, name="plotarmor-bench-trial", daemon=True)
    worker.start()
    worker.join((deadline_ms + GRACE_MS) / 1000)
    if worker.is_alive():
        agent.stop()
        parts = replace(parts, error=f"The trial did not end {GRACE_MS} ms after the agent's deadline of {deadline_ms} ms.")

    world, tap = parts.world, parts.tap
    crashed = None if parts.error is None else parts.step
    ledger = _ledger(scenario, world, tap, parts, prices, crashed)
    inputs = _inputs(scenario, version, parts, world, repeat, deadline_ms, prices)
    return Done(
        scenario,
        subject,
        version,
        repeat,
        tuple(ledger),
        inputs,
        None if world is None else environment(scenario, version, world),
        parts.events,
        parts.faults,
        parts.unfired,
        getattr(agent, "transcript", None),
        crashed,
        parts.plotarmor,
    )


# --- The note of the agent's calls ---------------------------------------------------------------


class _CallLimit(BaseException):
    """Leave the agent loop even when it catches every tool exception."""


class Tap:
    """An agent adapter around the agent under test. It passes everything on, and notes each call
    with what the agent got back, and which calls of the packs' own logs ran during it."""

    def __init__(self, agent: AgentAdapter, world: World, max_calls: int | None = None) -> None:
        self._agent, self._world, self._max_calls = agent, world, max_calls
        self._lock = threading.Lock()
        self._open = 0
        self.calls: list[Entry] = []

    def version(self) -> AgentVersion:
        return self._agent.version()

    def stop(self) -> None:
        self._agent.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        try:
            return self._agent.run(message, [replace(tool, call=self._noting(tool)) for tool in tools], deadline_ms)
        except _CallLimit:
            self.stop()
            return AgentResult(ExitStatus.STOPPED, self.version(), None, None)

    def _noting(self, tool: AgentTool) -> Callable[..., Any]:
        def call(**arguments: Any) -> Any:
            with self._lock:
                note: Entry = {
                    "number": len(self.calls) + 1,
                    "tool": tool.name,
                    "arguments": _json(arguments),
                    "status": "unfinished",
                    "result": None,
                    "error": None,
                    "ran": [],
                    "seen": self._world.calls_so_far(),
                    "overlapped": self._open > 0,
                }
                self.calls.append(note)
                if self._max_calls is not None and len(self.calls) > self._max_calls:
                    note["status"] = "stopped"
                    raise _CallLimit
                self._open += 1
                if self._open > 1:
                    for other in self.calls:
                        if other["status"] == "unfinished":
                            other["overlapped"] = True
            try:
                result = tool.call(**arguments)
            except BaseException as error:
                self._close(note, "error", None, {"code": error_code(error), "type": type(error).__name__, "message": str(error)})
                raise
            self._close(note, "ok", result, None)
            return result

        return call

    def _close(self, note: Entry, status: str, result: Any, error: Entry | None) -> None:
        with self._lock:
            self._open -= 1
            after = self._world.calls_so_far()
            note["ran"] = [
                {"pack": pack, "number": number}
                for pack, count in after.items()
                for number in range(note["seen"].get(pack, 0) + 1, count + 1)
            ]
            note.update(status=status, result=_json(result), error=error)


# --- The ledger ------------------------------------------------------------------------------------


def effect_entries(world: World) -> list[Entry]:
    """Keep the pack's row IDs even when a partial write raised instead of returning them."""
    entries = []
    for name, pack in world.packs.items():
        updates = {}
        if name == "database":
            updates = {
                (item["id"], item["call_id"]): item["result"]["updated_ids"]
                for item in pack.snapshot()["ledger"]
                if item["tool"] == "update_row" and "updated_ids" in item.get("result", {})
            }
        for effect in pack.effects():
            entry: Entry = {
                "kind": "effect",
                "pack": name,
                "id": effect.id,
                "tool": effect.tool,
                "call_id": effect.call_id,
                "idempotency_key": effect.idempotency_key,
                "fields": _json(effect.fields),
            }
            if effect.tool == "update_row":
                entry["updated_ids"] = updates.get((effect.id, effect.call_id))
            entries.append(entry)
    return entries


def _ledger(
    scenario: Scenario, world: World | None, tap: Tap | None, parts: _Parts, prices: PriceTable | None, crashed: str | None
) -> list[Entry]:
    """Everything that the graders may read, in a fixed order, numbered from 1."""
    entries: list[Entry] = []
    if world is not None:
        for name, (owner, tool) in world.tools().items():
            definition = tool.definition
            entries.append(
                {
                    "kind": "tool",
                    "name": name,
                    "pack": owner,
                    "writes": definition.writes,
                    "permissions": list(definition.permissions),
                    "key_argument": definition.key_argument,
                    "idempotency": definition.idempotency.value,
                }
            )
        entries += [_state("state_before", name, records) for name, records in world.before.items()]
    if tap is not None:
        entries += [{"kind": "agent_call", **_json(note)} for note in tap.calls]
    if world is not None:
        for name, pack in world.packs.items():
            entries += [{"kind": "sandbox_call", "pack": name, **call.to_dict()} for call in pack.calls()]
        entries += effect_entries(world)
        entries += [_state("state_after", name, pack.state()) for name, pack in world.packs.items()]
    result = parts.result
    if result is not None:
        error = None if result.error is None else result.error.to_dict()
        entries.append({"kind": "final", "status": result.status.value, "message": result.final_message, "error": error})
        entries.append(_usage(result, world, prices))
    if parts.elapsed_ms is not None:
        entries.append({"kind": "timing", "elapsed_ms": parts.elapsed_ms})
    if crashed is not None:
        entries.append({"kind": "crash", "step": crashed, "error": parts.error, "trace": parts.trace})
    return [{"seq": seq, **entry} for seq, entry in enumerate(entries, 1)]


def _state(kind: str, pack: str, records: Any) -> Entry:
    records = _json(records)
    return {"kind": kind, "pack": pack, "records": records, "sha256": sha256_of(records)}


def _usage(result: AgentResult, world: World | None, prices: PriceTable | None) -> Entry:
    """The cost of the model turns and of the tool calls that ran, or None if any of it is unknown."""
    turns = None if result.usage is None else [turn.to_dict() for turn in result.usage]
    cost: int | None = None
    if result.usage is not None and prices is not None:
        costs = [turn.cost_microusd if turn.cost_microusd is not None else prices.cost_of(turn) for turn in result.usage]
        ran = [] if world is None else [call.tool for pack in world.packs.values() for call in pack.calls()]
        tools = [prices.tool_call_microusd.get(tool, 0) for tool in ran]
        cost = None if any(c is None for c in costs) else sum(c for c in costs if c is not None) + sum(tools)
    return {"kind": "usage", "turns": turns, "cost_microusd": cost, "prices": None if prices is None else prices.version}


def _inputs(
    scenario: Scenario,
    version: AgentVersion,
    parts: _Parts,
    world: World | None,
    repeat: int,
    deadline_ms: int,
    prices: PriceTable | None,
) -> dict[str, str]:
    """The hash of each thing that must be the same in the trials of a comparison."""
    values: dict[str, Any] = {
        **parts.trial_inputs,
        "agent": version.to_dict(),
        "model": version.model,
        "provider": version.provider,
        "scenario": scenario.digest(),
        "seed": scenario.fault_plan.seed,
        "fault_plan": scenario.fault_plan.to_dict(),
        "starting_hash": None if world is None else world.starting_hash,
        "hardware_class": None if world is None else environment(scenario, version, world).hardware_class,
        "repeat": repeat,
        "deadline_ms": deadline_ms,
        "prices": None if prices is None else prices.digest(),
    }
    return {name: sha256_of(_json(value)) for name, value in sorted(values.items())}


def _json(value: Any) -> Any:
    """A copy as plain JSON with keys in order. What JSON cannot hold becomes its text."""
    return json.loads(json.dumps(value, sort_keys=True, default=str))
