"""Counts of the Shield's decisions, computed from the recorded events and from nothing else."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from plotarmor.schema import Decision, Event, RunEnded, ShieldDecision, ToolCall


@dataclass(frozen=True, slots=True)
class DecisionCount:
    """`tool` is None when the record of the call is missing. `enforced` is False when the call went on
    regardless, which is so for every decision in observe mode."""

    org_id: str
    project_id: str
    tool: str | None
    decision: Decision
    enforced: bool
    count: int


@dataclass(frozen=True, slots=True)
class ShieldMetrics:
    """If `lost_events` or `open_runs` is not 0, the record is incomplete and the counts can be too low.
    An open run has not ended, or its end was not recorded."""

    decisions: tuple[DecisionCount, ...]
    runs: int
    open_runs: int
    lost_events: int


def shield_metrics(events: Iterable[Event]) -> ShieldMetrics:
    """The events of any number of runs, each run in its own order. A call counts once: a claim that is
    made again gives it a second decision, and the last one is what happened."""
    tools: dict[tuple[str, str, str, str], str] = {}
    last: dict[tuple[str, str, str, str, str | None, int | None], ShieldDecision] = {}
    lost: dict[tuple[str, str, str], int | None] = {}
    for event in events:
        run, body = (event.org_id, event.project_id, event.run_id), event.body
        lost.setdefault(run, None)
        if isinstance(body, ToolCall):
            tools[(*run, body.call_id)] = body.tool
        elif isinstance(body, ShieldDecision):
            last[(*run, body.call_id, body.action_key, body.slot)] = body
        elif isinstance(body, RunEnded):
            lost[run] = body.lost_events
    counts = Counter(
        (call[0], call[1], tools.get(call[:4]), decision.decision, decision.enforced)
        for call, decision in last.items()
    )
    return ShieldMetrics(
        decisions=tuple(
            DecisionCount(*key, count)
            for key, count in sorted(
                counts.items(), key=lambda item: (*item[0][:2], item[0][2] or "", *item[0][3:])
            )
        ),
        runs=len(lost),
        open_runs=sum(count is None for count in lost.values()),
        lost_events=sum(count or 0 for count in lost.values()),
    )
