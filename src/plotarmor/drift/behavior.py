"""The behaviors that can be measured on production runs, and the one rule that compares a value.

Each measure returns the value of one run with the record that shows it, or what is missing. The
value of a window is the mean over its runs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property

from plotarmor.contract import RunResult, Status
from plotarmor.schema import (
    Behavior,
    Check,
    Delegation,
    Event,
    EvidenceRef,
    RecordType,
    ResultStatus,
    RunEnded,
    RunOutcome,
    RunStarted,
    ToolAdded,
    ToolCall,
    ToolDef,
    ToolResult,
)

SHOWN = 20
COST = ("cost_per_success_microusd",)  # judged by the claim `economics`, never by drift


@dataclass(frozen=True)
class ObservedRun:
    """One production run with its sub-agents: all their events, those of the first run first, and the
    referee's result if there is one. `passport.read_work` reads them in this order."""

    events: tuple[Event, ...]
    result: RunResult | None = None

    @property
    def run_id(self) -> str:
        return self.events[0].run_id

    @property
    def start(self) -> RunStarted:
        body = self.events[0].body
        assert isinstance(body, RunStarted)  # `compare` refuses events without the start
        return body

    @cached_property
    def runs(self) -> dict[str, list[Event]]:
        out: dict[str, list[Event]] = {}
        for event in self.events:
            out.setdefault(event.run_id, []).append(event)
        return out

    @cached_property
    def end(self) -> Event | None:
        """The end of the first run."""
        return next((e for e in self.runs[self.run_id] if isinstance(e.body, RunEnded)), None)

    @cached_property
    def tools(self) -> dict[str, ToolDef]:
        """Also those of the sub-agents. If two of them define one tool differently, both are here."""
        found: list[ToolDef] = []
        for event in self.events:
            if isinstance(event.body, RunStarted):
                found += event.body.tools
            elif isinstance(event.body, ToolAdded):
                found.append(event.body.tool)
        return {f"{tool.name}@{tool.digest()}": tool for tool in found}

    @cached_property
    def writers(self) -> frozenset[str]:
        """Every tool that was called and is not declared as a read."""
        writes = {tool.name for tool in self.tools.values() if tool.writes}
        reads = {tool.name for tool in self.tools.values()} - writes
        called = {event.body.tool for event in self.events if isinstance(event.body, ToolCall)}
        return frozenset(called - reads)

    @cached_property
    def gap(self) -> str | None:
        """Why a count over this run could be too low."""
        for run_id, events in self.runs.items():
            ends = [event.body for event in events if isinstance(event.body, RunEnded)]
            if not ends:
                return f"the end of {run_id}"
            if ends[0].lost_events or [event.seq for event in events] != list(range(1, len(events) + 1)):
                return f"the lost events of {run_id}"
        for event in self.events:
            if isinstance(event.body, Delegation) and event.body.child_run_id not in self.runs:
                return f"the record of sub-agent run {event.body.child_run_id}"
        return None

    def cite(self, event: Event, path: str) -> EvidenceRef:
        return EvidenceRef.to(event.run_id, RecordType.EVENT, str(event.seq), event.to_dict(), path)


Measured = tuple[float, EvidenceRef] | str
Measure = Callable[[ObservedRun], Measured]


def _completed(run: ObservedRun) -> Measured:
    end = run.end
    if end is None:
        return f"the end of {run.run_id}"
    assert isinstance(end.body, RunEnded)
    return float(end.body.outcome is RunOutcome.COMPLETED), run.cite(end, "body.outcome")


def _succeeded(run: ObservedRun) -> Measured:
    for i, finding in enumerate(run.result.findings if run.result else ()):
        if finding.check == "outcome.requested_effects" and finding.status in (Status.MET, Status.NOT_MET):
            assert run.result is not None
            record, kind = run.result.to_dict(), RecordType.RUN_RESULT
            ref = EvidenceRef.to(run.run_id, kind, run.run_id, record, f"findings.{i}.status")
            return float(finding.status is Status.MET), ref
    return f"the outcome of {run.run_id}"


def _count(choose: Callable[[ObservedRun, Event], bool]) -> Measure:
    def measure(run: ObservedRun) -> Measured:
        if run.gap is not None:
            return run.gap
        end = run.end
        assert end is not None
        # The count needs every event. The end says that none was lost.
        return float(sum(choose(run, event) for event in run.events)), run.cite(end, "body.lost_events")

    return measure


def _is_write(run: ObservedRun, event: Event) -> bool:
    return isinstance(event.body, ToolCall) and event.body.tool in run.writers


def _is_failed(run: ObservedRun, event: Event) -> bool:
    return isinstance(event.body, ToolResult) and event.body.status is not ResultStatus.OK


BEHAVIORS: dict[str, Measure] = {
    "completion_rate": _completed,
    "success_rate": _succeeded,
    "tool_calls_per_run": _count(lambda run, event: isinstance(event.body, ToolCall)),
    "write_calls_per_run": _count(_is_write),
    "failed_calls_per_run": _count(_is_failed),
}


def compare_value(measured: float, runs: int, baseline: Behavior) -> tuple[Status, str]:
    """The only place that compares a behavior with its limit.

    The rule is fixed: the value of the recorded runs against the owner's limit. It says nothing about
    future runs, so a small window is judged like a large one, and the number of runs is shown.
    """
    low, high = baseline.lowest, baseline.highest
    outside = (low is not None and measured < low) or (high is not None and measured > high)
    limits = [f"at least {low:g}"] if low is not None else []
    limits += [f"at most {high:g}"] if high is not None else []
    text = (
        f"{measured:.4g} over {runs} runs. The limit is {' and '.join(limits)}. "
        f"In the test before release it was {baseline.measured:.4g}."
    )
    return (Status.NOT_MET if outside else Status.MET), text


def behavior_checks(behaviors: Sequence[Behavior], runs: Sequence[ObservedRun]) -> tuple[Check, ...]:
    judged = [item for item in behaviors if item.name not in COST]
    if not judged:
        text = "The owner marked no behavior as comparable, so nobody can say that it stayed the same."
        missing = ("a behavior that the owner marked as comparable",)
        return (Check("drift.behavior", None, Status.NOT_ASSESSED, text, (), missing),)
    return tuple(_behavior(item, runs) for item in judged)


def _behavior(item: Behavior, runs: Sequence[ObservedRun]) -> Check:
    limit = {"lowest": item.lowest, "highest": item.highest, "baseline": item.measured}
    measure = BEHAVIORS.get(item.name)

    def unknown(text: str, *missing: str) -> Check:
        rest = len(missing) - SHOWN
        shown = missing[:SHOWN] + ((f"and {rest} more",) if rest > 0 else ())
        return Check("drift.behavior", item.name, Status.NOT_ASSESSED, text, (), shown, None, limit)

    if measure is None:
        known = ", ".join(BEHAVIORS)
        return unknown(f"PlotArmor cannot measure this in production. It knows {known}.", "a way to measure it")
    if not runs:
        return unknown("There was no run in the window.", "a run")
    found = [measure(run) for run in runs]
    missing = tuple(value for value in found if isinstance(value, str))
    if missing:
        return unknown(f"It is not known for {len(missing)} of {len(runs)} runs.", *missing)
    values = [value for value in found if not isinstance(value, str)]
    mean = sum(value for value, _ in values) / len(values)
    status, text = compare_value(mean, len(values), item)
    refs = tuple(ref for _, ref in values[:SHOWN])
    return Check("drift.behavior", item.name, status, text, refs, (), mean, limit)
