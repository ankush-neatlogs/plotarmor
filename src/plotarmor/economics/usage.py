"""Priced model and tool usage from the recorded events of one run."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from plotarmor.contract import ContractError, Usage, UsageKind
from plotarmor.schema import (
    Decision,
    Event,
    Message,
    ModelUsage,
    PriceTable,
    ResultStatus,
    RunEnded,
    ShieldDecision,
    ToolCall,
    ToolResult,
)


@dataclass(frozen=True, slots=True)
class _Item:
    id: str
    kind: UsageKind
    call_id: str | None
    cost_microusd: int | None


def _evaluate(
    events: Iterable[Event], prices: PriceTable | None
) -> tuple[tuple[Usage, ...] | None, str | None]:
    ordered = sorted(events, key=lambda event: event.seq)
    seqs = [event.seq for event in ordered]
    if len(set(seqs)) != len(seqs):
        raise ContractError("events", "repeats a seq")
    if seqs != list(range(1, len(seqs) + 1)):
        first_bad = next(
            (index + 1 for index, seq in enumerate(seqs) if seq != index + 1), 1
        )
        return None, f"the event sequence has a gap at seq {first_bad}"

    turns: list[ModelUsage] = []
    calls: list[ToolCall] = []
    decisions: dict[str, ShieldDecision] = {}
    results: dict[str, ToolResult] = {}
    by_model_id: dict[str, str] = {}
    seen_calls: set[str] = set()
    saw_round_end = False
    missing_call: str | None = None
    lost = 0
    for event in ordered:
        body = event.body
        if isinstance(body, ModelUsage):
            turns.append(body)
            saw_round_end = False
        elif isinstance(body, ToolResult):
            results[body.call_id] = body
            saw_round_end = True
        elif isinstance(body, Message):
            saw_round_end = True
        elif isinstance(body, ToolCall):
            if body.call_id in seen_calls:
                raise ContractError("events", f"repeats call id {body.call_id!r}")
            seen_calls.add(body.call_id)
            calls.append(body)
            if body.model_call_id is not None:
                by_model_id[body.model_call_id] = body.call_id
            # A framework may run the calls of one turn one after another, so results come between.
            asked = body.model_call_id is not None and any(body.model_call_id in turn.chose for turn in turns)
            if saw_round_end and not asked and missing_call is None:
                missing_call = body.call_id
        elif isinstance(body, ShieldDecision):
            decisions[body.call_id] = body
        elif isinstance(body, RunEnded):
            lost += body.lost_events

    if lost:
        return None, f"the run reports {lost} lost events"
    if not turns:
        return None, "the run has no model usage event"
    if missing_call is not None:
        return None, (
            f"call {missing_call!r} has no model usage event since the last tool result or message"
        )

    items: list[_Item] = []
    seen_items: set[str] = set()

    def add(item: _Item) -> None:
        if item.id in seen_items:
            raise ContractError("usage", f"repeats id {item.id!r}")
        seen_items.add(item.id)
        items.append(item)

    for turn in turns:
        cost = turn.cost_microusd
        if cost is None and prices is not None:
            cost = prices.cost_of(turn)
        if cost is None:
            return None, (
                f"the cost of model {turn.model!r} in usage {turn.usage_id!r} is unknown"
            )
        chosen = [by_model_id.get(name) for name in turn.chose]
        paid_for = chosen[0] if len(chosen) == 1 else None
        add(_Item(turn.usage_id, UsageKind.MODEL, paid_for, cost))
    for call in calls:
        decision = decisions.get(call.call_id)
        answered = (
            decision is not None
            and decision.enforced
            and decision.decision is not Decision.RUN
        )
        result = results.get(call.call_id)
        if answered or (result is not None and result.status is ResultStatus.REFUSED):
            continue
        cost = prices.tool_call_microusd.get(call.tool) if prices is not None else None
        if cost is None:
            return None, f"the cost of tool {call.tool!r} for call {call.call_id!r} is unknown"
        add(_Item(f"tool-{call.call_id}", UsageKind.TOOL, call.call_id, cost))
    out = [Usage(item.id, item.kind, item.call_id, item.cost_microusd) for item in items]
    return tuple(out), None


def usage_from_events(
    events: Iterable[Event], prices: PriceTable | None = None
) -> tuple[Usage, ...] | None:
    """Usage items tied to the call each item paid for. None when the cost is unknown."""
    return _evaluate(events, prices)[0]


def usage_problem(events: Iterable[Event], prices: PriceTable | None = None) -> str | None:
    """Why usage from these events is unknown, or None when it is known."""
    return _evaluate(events, prices)[1]
