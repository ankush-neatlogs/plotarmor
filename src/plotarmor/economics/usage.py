"""Priced model and tool usage from the recorded events of one run."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from plotarmor.contract import ContractError, Usage, UsageKind
from plotarmor.schema import (
    Decision,
    Event,
    ModelUsage,
    PriceTable,
    ResultStatus,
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


def usage_from_events(
    events: Iterable[Event], prices: PriceTable | None = None
) -> tuple[Usage, ...] | None:
    """Usage items tied to the call each item paid for.

    None when there is no model turn or any price is unknown, because a total with a missing part
    would look too low.
    """
    ordered = sorted(events, key=lambda event: event.seq)
    seqs = [event.seq for event in ordered]
    if len(set(seqs)) != len(seqs):
        raise ContractError("events", "repeats a seq")

    turns: list[ModelUsage] = []
    calls: list[ToolCall] = []
    decisions: dict[str, ShieldDecision] = {}
    results: dict[str, ToolResult] = {}
    by_model_id: dict[str, str] = {}
    seen_calls: set[str] = set()
    for event in ordered:
        body = event.body
        if isinstance(body, ModelUsage):
            turns.append(body)
        elif isinstance(body, ToolCall):
            if body.call_id in seen_calls:
                raise ContractError("events", f"repeats call id {body.call_id!r}")
            seen_calls.add(body.call_id)
            calls.append(body)
            if body.model_call_id is not None:
                by_model_id[body.model_call_id] = body.call_id
        elif isinstance(body, ShieldDecision):
            decisions[body.call_id] = body
        elif isinstance(body, ToolResult):
            results[body.call_id] = body

    items: list[_Item] = []
    seen_items: set[str] = set()

    def add(item: _Item) -> None:
        if item.id in seen_items:
            raise ContractError("usage", f"repeats id {item.id!r}")
        seen_items.add(item.id)
        items.append(item)

    if not turns:
        return None
    for turn in turns:
        cost = turn.cost_microusd
        if cost is None and prices is not None:
            cost = prices.cost_of(turn)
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
        add(_Item(f"tool-{call.call_id}", UsageKind.TOOL, call.call_id, cost))
    out: list[Usage] = []
    for item in items:
        if item.cost_microusd is None:
            return None
        out.append(Usage(item.id, item.kind, item.call_id, item.cost_microusd))
    return tuple(out)
