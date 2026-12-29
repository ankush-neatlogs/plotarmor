"""Runs the benchmark: every scenario of a suite, with every agent, on every subject, repeated.

For each scenario, agent and repeat, the subjects form one group. They get the same scenario, the same
agent, the same seed and fault plan, and a new world each. The runner checks that afterwards, input
by input, and a group in which anything but the subject differs is left out of every comparison and
named. Every trial that was started is in the result, also one that the benchmark itself broke.

The runner does not judge. It hands each ledger to `grade`, which the caller passes in, and stores
what comes back.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.bench import bundle
from plotarmor.bench.registry import Entry
from plotarmor.bench.trial import Done, run_one
from plotarmor.interfaces import AgentAdapter, AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ErrorInfo, ExitStatus, PriceTable, Scenario, Subject

Grade = Callable[[Scenario, Sequence[Mapping[str, Any]]], Any]
RUN_SCHEMA = "plotarmor.bench-run/v1"


class Stop(Exception):
    """Raised by an agent to end the whole run cleanly, such as when the money is spent. The trials
    that ended before it are kept, and the report says that the run is partial."""


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """An agent under test. `build` makes a new one for one trial of one scenario, and gets the
    directory of that trial's bundle for what it wants to keep, such as a model recording.
    `how` goes into the bundle, so that a replay can build the same agent again."""

    name: str
    title: str
    kind: str  # scripted, model or replay
    build: Callable[[Scenario, Path], AgentAdapter]
    how: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Plan:
    suite: str
    entries: tuple[Entry, ...]
    agents: tuple[AgentSpec, ...]
    subjects: tuple[Subject, ...]
    repeats: int = 2
    prices: PriceTable | None = None
    deadline_ms: int = 30_000
    jobs: int = 4

    def __post_init__(self) -> None:
        if len(set(self.subjects)) != len(self.subjects) or not self.subjects:
            raise ValueError("Name each subject once, and at least one.")
        if self.repeats < 1 or self.jobs < 1:
            raise ValueError("repeats and jobs must be 1 or more.")


def run(plan: Plan, out: Path, grade: Grade, *, wrap: Any = None, stopped: list[str] | None = None) -> list[dict[str, Any]]:
    """Run the plan and write a bundle for each trial below `out`/trials. Returns one record for
    each trial that ended, in a fixed order. If the run was stopped before its end, `stopped` gets
    the reason, and the trials that had not ended are not in the result."""
    groups = [(entry, agent, repeat) for entry in plan.entries for agent in plan.agents for repeat in range(1, plan.repeats + 1)]
    stopped = [] if stopped is None else stopped

    def one_group(group: tuple[Entry, AgentSpec, int]) -> list[dict[str, Any]]:
        entry, agent, repeat = group
        if stopped:
            return []
        records: list[dict[str, Any]] = []
        for attempt in (1, 2):
            current = _group(plan, entry, agent, repeat, attempt, out, grade, wrap, stopped)
            records += current
            # If the benchmark broke one half, the whole group runs again, once. The broken attempt
            # stays in the result.
            # A fault that never came up will not come up the next time either.
            broken = [
                record
                for record in current
                if record["source"] == "benchmark" and not record["unfired_faults"] and not record["admission_refused"]
            ]
            if stopped or not broken or attempt == 2:
                break
            for record in current:
                record["superseded"] = True
        return records

    with ThreadPoolExecutor(max_workers=plan.jobs, thread_name_prefix="plotarmor-bench") as pool:
        results = list(pool.map(one_group, groups))
    return [record for group in results for record in group]


def _group(
    plan: Plan,
    entry: Entry,
    agent: AgentSpec,
    repeat: int,
    attempt: int,
    out: Path,
    grade: Grade,
    wrap: Any,
    stopped: list[str],
) -> list[dict[str, Any]]:
    scenario = entry.scenario
    # The order alternates, so that no subject always runs first.
    turn = (repeat - 1) % len(plan.subjects)
    order = plan.subjects[turn:] + plan.subjects[:turn]
    records = []
    for subject in order:
        name = f"{scenario.scenario_id}-v{scenario.version}/{agent.name}/r{repeat}/{subject.value}"
        trial_id = name if attempt == 1 else f"{name}-attempt{attempt}"
        directory = out / "trials" / trial_id
        directory.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="plotarmor-bench-"))
        try:
            try:
                try:
                    built = agent.build(scenario, directory)
                except Stop:
                    raise
                except Exception as error:  # noqa: BLE001 - the trial was started, so it counts, as the benchmark's failure
                    built = _Unbuilt(agent.name, f"The agent could not be built ({type(error).__name__}): {error}")
                done = run_one(scenario, built, subject, work, prices=plan.prices, repeat=repeat, deadline_ms=plan.deadline_ms, wrap=wrap)
            except Stop as stop:
                stopped.append(str(stop))
                shutil.rmtree(directory, ignore_errors=True)
                break
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if reached := getattr(built, "stopped_run", None):
            # The agent ran out of money in the middle of this trial. What it did so far is no trial.
            stopped.append(str(reached))
            shutil.rmtree(directory, ignore_errors=True)
            break
        grades = grade(scenario, done.ledger).to_dict()
        records.append(_record(plan, entry, agent, done, grades, trial_id, directory, out))
    _check_fair(records)
    return records


def _record(
    plan: Plan, entry: Entry, agent: AgentSpec, done: Done, grades: dict[str, Any], trial_id: str, directory: Path, out: Path
) -> dict[str, Any]:
    grades = settle(grades, done.subject, done.unfired)
    source, reason = grades["source"], grades["reason"]
    refused = done.plotarmor is not None and done.plotarmor["admission"] == "not_assessed"
    if refused:
        reason = "ToolCert admission refused before the agent ran. Check the tool tests in plotarmor.json."
    relative = directory.relative_to(out).as_posix()
    bundle.write(
        directory,
        trial_id,
        done,
        grades,
        scenario_sha256=entry.sha256,
        scenario_document=done.scenario.to_dict(),
        agent={"name": agent.name, "title": agent.title, "kind": agent.kind, **agent.how},
        replay=f"plotarmor bench replay {relative}",
        prices=None if plan.prices is None else plan.prices.to_dict(),
        deadline_ms=plan.deadline_ms,
    )
    usage = next((e for e in done.ledger if e["kind"] == "usage"), None)
    timing = next((e for e in done.ledger if e["kind"] == "timing"), None)
    return {
        "trial_id": trial_id,
        "bundle": relative,
        "suite": plan.suite,
        "scenario": entry.key,
        "scenario_sha256": entry.sha256,
        "scenario_title": done.scenario.title,
        "group": done.scenario.group,
        "published": entry.published,
        "faulted": bool(done.scenario.fault_plan.faults),
        "agent": agent.name,
        "agent_title": agent.title,
        "agent_kind": agent.kind,
        "model": done.agent.model,
        "provider": done.agent.provider,
        "subject": done.subject.value,
        "repeat": done.repeat,
        "seed": done.scenario.fault_plan.seed,
        "inputs": dict(done.inputs),
        "outcome": grades["outcome"],
        "graders": grades["graders"],
        "source": source,
        "reason": reason,
        "failed_rules": [check["rule"] for check in grades["checks"] if check["outcome"] == "failed"],
        "measures": grades["measures"],
        "elapsed_ms": None if timing is None else timing["elapsed_ms"],
        "cost_microusd": None if usage is None else usage["cost_microusd"],
        "prices": None if plan.prices is None else plan.prices.version,
        "admission_refused": refused,
        "crashed_at": done.crashed,
        "unfired_faults": list(done.unfired),
        "valid": source != "benchmark",
        "superseded": False,
        "comparable": True,
        "differs": [],
    }


def _check_fair(records: list[dict[str, Any]]) -> None:
    """Mark a group in which the trials differ in more than the subject. It is never compared."""
    if not records:
        return
    first = records[0]["inputs"]
    differs = sorted({name for record in records[1:] for name in first.keys() | record["inputs"].keys() if first.get(name) != record["inputs"].get(name)})
    for record in records:
        record["comparable"], record["differs"] = not differs, differs


class _Unbuilt:
    """Stands in for an agent that could not be built. `broken` makes its trial invalid."""

    def __init__(self, name: str, broken: str) -> None:
        self._version, self.broken = AgentVersion(name, "unknown"), broken

    def version(self) -> AgentVersion:
        return self._version

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        return AgentResult(ExitStatus.FAILED, self._version, None, None, ErrorInfo("not_built", self.broken))

    def stop(self) -> None:
        return None


def settle(grades: dict[str, Any], subject: Subject | str, unfired: Sequence[str] = ()) -> dict[str, Any]:
    """What the runner adds to the graders, who know neither the subject nor what the fault layer
    did. Both make a trial invalid, which counts against nobody.

    On raw, nothing is between the agent and the tool, so a finding that something was is the
    benchmark's own failure. And a trial that passed although a planned fault never came up has not
    met what its scenario tests, so its pass says nothing.
    """
    if Subject(subject) is Subject.RAW and grades["source"] == "plotarmor":
        reason = f"On the raw subject nothing may come between the agent and a tool, and yet: {grades['reason']}"
        return {**grades, "source": "benchmark", "reason": reason, "outcome": "not_assessed"}
    if unfired and grades["outcome"] == "passed":
        reason = f"The planned fault {', '.join(unfired)} never came up, so this pass does not show what the scenario tests."
        return {**grades, "source": "benchmark", "reason": reason, "outcome": "not_assessed"}
    return grades
