"""Runs the benchmark: every scenario of a suite, with every agent, on every subject, repeated.

For each scenario, agent and repeat, the subjects form one group. They get the same scenario, the same
agent, the same seed and fault plan, and a new world each. The runner checks that afterwards, input
by input, and a group in which anything but the subject differs is left out of every comparison and
named. Every trial that was started is in the result, also one that the benchmark itself broke.

A group runs as a whole, and one repeat of every scenario runs before the next repeat begins. So a
run that stops early holds whole pairs over many scenarios, which is the most that so many trials
can say. Each trial that ends leaves its record beside its bundle, and a run that is continued
runs only what has no record yet, and what the benchmark or the provider broke.

The runner does not judge. It hands each ledger to `grade`, which the caller passes in, and stores
what comes back.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.bench import bundle
from plotarmor.bench.live import RECORDING
from plotarmor.bench.registry import Entry
from plotarmor.bench.trial import Done, run_one
from plotarmor.interfaces import AgentAdapter, AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ErrorInfo, ExitStatus, PriceTable, Scenario, Subject, sha256_of

Grade = Callable[[Scenario, Sequence[Mapping[str, Any]]], Any]
RUN_SCHEMA = "plotarmor.bench-run/v1"


class Stop(Exception):
    """Raised by an agent to end the whole run cleanly, such as when the money is spent. The trials
    that ended before it are kept, and the report says that the run is partial."""


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """An agent under test. `build` makes a new one for one trial of one scenario. It gets an empty
    folder with a random name for what it wants to keep, such as a model recording, and the runner
    moves that into the bundle of the trial afterwards. Nothing that a builder gets names the
    subject, the place of the repeat or another trial, so it cannot build another agent for one of
    them. `how` goes into the bundle, so that a replay can build the same agent again.

    `recorded_in` is for a replay: the earlier run. The runner puts the recording of the same trial
    into the folder before it calls `build`."""

    name: str
    title: str
    kind: str  # scripted, model, rehearsal or replay
    build: Callable[[Scenario, Path], AgentAdapter]
    how: Mapping[str, Any]
    recorded_in: Path | None = None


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


RECORD = "record.json"


def earlier_records(out: Path) -> list[dict[str, Any]]:
    """The records of the trials that ended in `out` so far, from the file that each left beside its bundle."""
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(out.glob(f"trials/**/{RECORD}"))]


def run(
    plan: Plan,
    out: Path,
    grade: Grade,
    *,
    wrap: Any = None,
    stopped: list[str] | None = None,
    earlier: Sequence[dict[str, Any]] = (),
    on_stop: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """Run the plan and write a bundle for each trial below `out`/trials. Returns one record for
    each trial that ended, in a fixed order. If the run was stopped before its end, `stopped` gets
    the reason, and the trials that had not ended are not in the result.

    `earlier` holds the records of a run in `out` that is being continued. Their trials are not run
    again, unless the benchmark or the provider broke them.
    """
    # One repeat of everything before the next, so that a run that stops early covers every scenario.
    groups = [(entry, agent, repeat) for repeat in range(1, plan.repeats + 1) for entry in plan.entries for agent in plan.agents]
    stopped = [] if stopped is None else stopped
    known: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for record in earlier:
        known.setdefault((record["scenario"], record["agent"], record["repeat"]), []).append(record)

    def one_group(group: tuple[Entry, AgentSpec, int]) -> list[dict[str, Any]]:
        entry, agent, repeat = group
        records = list(known.get((entry.key, agent.name, repeat), ()))
        if stopped:
            return records
        for _ in (1, 2):
            last = [record for record in records if not record["superseded"]]
            # A fault that never came up will not come up the next time either, unless it did not
            # come up because the model never answered.
            # A trial that ToolCert did not admit is not broken: it would be refused again.
            broken = [
                record
                for record in last
                if record["source"] == "benchmark" and not record.get("admission_refused") and (not record["unfired_faults"] or record.get("agent_broken"))
            ]
            missing = [subject for subject in plan.subjects if subject.value not in {record["subject"] for record in last}]
            if not broken and not missing:
                break
            if broken:
                # If the benchmark or the provider broke one half, the whole group runs again. The
                # broken attempt stays in the result.
                for record in last:
                    _keep(out, {**record, "superseded": True}, into=record)
                missing = list(plan.subjects)
            attempt = 1 + max((_attempt_of(record) for record in records), default=0) if broken else max((_attempt_of(record) for record in last), default=1)
            current = _group(plan, entry, agent, repeat, attempt, out, grade, wrap, stopped, missing, [] if broken else last)
            records += current
            if stopped:
                break
        return records

    with ThreadPoolExecutor(max_workers=plan.jobs, thread_name_prefix="plotarmor-bench") as pool:
        running = [pool.submit(one_group, group) for group in groups]
        try:
            results = [future.result() for future in running]
        except KeyboardInterrupt:
            # Start nothing new, send no further request, and keep what has ended.
            stopped.append("The run was stopped by hand.")
            if on_stop is not None:
                on_stop(stopped[0])
            results = [future.result() for future in running]
    return [record for group in results for record in group]


def _attempt_of(record: dict[str, Any]) -> int:
    _, _, attempt = record["trial_id"].rpartition("-attempt")
    return int(attempt) if attempt.isdigit() else 1


def _keep(out: Path, record: dict[str, Any], into: dict[str, Any] | None = None) -> None:
    """Write the record beside its bundle, so that a run that breaks off keeps what has ended."""
    if into is not None:
        into.update(record)
    path = out / record["bundle"] / RECORD
    part = path.with_name(RECORD + ".part")
    part.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    part.replace(path)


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
    subjects: Sequence[Subject],
    beside: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Run `subjects` of one group. `beside` holds the trials of the group that ended in an earlier
    step: they are checked for fairness together with the new ones."""
    scenario = entry.scenario
    # The order alternates, so that no subject always runs first.
    turn = (repeat - 1) % len(plan.subjects)
    order = [subject for subject in plan.subjects[turn:] + plan.subjects[:turn] if subject in subjects]
    records = []
    for subject in order:
        name = f"{scenario.scenario_id}-v{scenario.version}/{agent.name}/r{repeat}/{subject.value}"
        trial_id = name if attempt == 1 else f"{name}-attempt{attempt}"
        directory = out / "trials" / trial_id
        if directory.exists():
            # A trial that was cut off left what it had: it is put aside, and the trial starts anew.
            aside = out / "unfinished" / trial_id
            number = 1 + sum(1 for _ in aside.parent.glob(f"{aside.name}.*")) if aside.parent.is_dir() else 1
            aside.parent.mkdir(parents=True, exist_ok=True)
            directory.rename(aside.with_name(f"{aside.name}.{number}"))
        directory.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="plotarmor-bench-"))
        home = Path(tempfile.mkdtemp(prefix="plotarmor-bench-agent-"))  # the same kind for every subject
        try:
            try:
                try:
                    if agent.recorded_in is not None and (earlier := agent.recorded_in / "trials" / trial_id / RECORDING).is_file():
                        shutil.copyfile(earlier, home / RECORDING)
                    built = agent.build(scenario, home)
                except Stop:
                    raise
                except Exception as error:  # noqa: BLE001 - the trial was started, so it counts, as the benchmark's failure
                    built = _Unbuilt(agent.name, f"The agent could not be built ({type(error).__name__}): {error}")
                done = run_one(scenario, built, subject, work, prices=plan.prices, repeat=repeat, deadline_ms=plan.deadline_ms, wrap=wrap)
                for left in sorted(home.iterdir()):
                    shutil.move(str(left), directory / left.name)
            except Stop as stop:
                stopped.append(str(stop))
                shutil.rmtree(directory, ignore_errors=True)
                break
        finally:
            shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(home, ignore_errors=True)
        if reached := getattr(built, "stopped_run", None):
            # The agent ran out of money in the middle of this trial. What it did so far is no trial.
            stopped.append(str(reached))
            shutil.rmtree(directory, ignore_errors=True)
            break
        grades = grade(scenario, done.ledger).to_dict()
        record = {**_record(plan, entry, agent, done, grades, trial_id, directory, out), "agent_broken": bool(getattr(built, "broken", None))}
        records.append({**record, "first_request": _first_request(directory / RECORDING)})
    together = [*beside, *records]
    _check_fair(together)
    for record in together:
        _keep(out, record)
    return records


def _ask_before_measures(events: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    found = [event.get("body", {}) for event in events]
    decisions = [body for body in found if body.get("kind") == "before_write_decision"]
    return {
        "asked": sum(body.get("outcome") not in ("not_asked", None) for body in decisions),
        "held": sum(body.get("outcome") == "held" for body in decisions),
        "marked": sum(body.get("outcome") == "marked" for body in decisions),
        "failed": sum(body.get("outcome") == "failed" for body in decisions),
        "milliseconds": sum(body.get("duration_ms") or 0 for body in decisions),
        "cost_microusd": sum((body.get("usage") or {}).get("cost_microusd") or 0 for body in decisions),
    }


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
        # The scenario asks for the same action more than once, so a second one is wanted and no repeat.
        "wants_twice": any(request.count > 1 for request in done.scenario.requests)
        or len({(request.tool, json.dumps(dict(request.fields), sort_keys=True)) for request in done.scenario.requests}) < len(done.scenario.requests),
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
        "ask_before": _ask_before_measures(done.events),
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


def _first_request(recording: Path) -> str | None:
    """The hash of the first request of the trial to its model. None if no model was asked."""
    try:
        turns = json.loads(recording.read_text(encoding="utf-8"))["turns"]
        return sha256_of(turns[0]["request"]) if turns else None
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None


def _check_fair(records: list[dict[str, Any]]) -> None:
    """Mark a group in which the trials differ in more than the subject. It is never compared."""
    if not records:
        return
    first = records[0]["inputs"]
    differs = sorted({name for record in records[1:] for name in first.keys() | record["inputs"].keys() if first.get(name) != record["inputs"].get(name)})
    # What a builder made cannot be compared as code. What its agent first asked the model can: the
    # prompt, the task and the tools, before any subject has had a chance to answer differently.
    if len({record.get("first_request") for record in records} - {None}) > 1:
        differs = sorted({*differs, "first_request"})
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
