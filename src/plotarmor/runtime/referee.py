"""Turns the stored events of a run into the `Run` that the referee checks.

docs/architecture.md has the table that this follows. What is not on record stays missing: the
referee then says `not_assessed`. The referee has no word for a value that was recorded in part, so
the definition of such a tool is left out, and its checks are `not_assessed` too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from plotarmor.contract import FAULT_NAMES, RUN_SCHEMA, Claim, Run, _plain, canonical_json
from plotarmor.runtime.effects import Calls
from plotarmor.runtime.payloads import parse_record
from plotarmor.schema import (
    Decision,
    EffectsRead,
    ErrorMeaning,
    Event,
    FaultApplied,
    Message,
    ModelUsage,
    Payload,
    PayloadState,
    PriceTable,
    ResultStatus,
    SideEffectKind,
    ToolDef,
)

_NAME = re.compile(r"[A-Za-z0-9_-]+")  # the names that the referee can cite


def to_run(
    events: Iterable[Event],
    *,
    claim_types: Sequence[str] = (),
    max_cost_per_success_microusd: int | None = None,
    prices: PriceTable | None = None,
    claims: Sequence[Claim] | None = None,
    unclassified_text: Sequence[str] = (),
    title: str | None = None,
) -> Run:
    """`events` are those of one run and its sub-agents, as `armor.read` returns them.

    `claim_types` and the cost limit are the owner's policy. `claims` and `unclassified_text` come
    from the lane that reads the final message; None means that nobody read it."""
    calls = Calls(events)
    context = calls.context
    effects = _effects(calls) if calls.complete else None
    made = [_call(calls, call_id) for call_id in calls.made]
    _add_retries(calls, made)
    cut = {call["tool"] for call in made if _is_cut(calls, call["id"], effects)}
    tools = [_tool(tool) for tool in calls.tools.values() if tool.name not in cut]
    protected = [tool for tool in calls.tools.values() if tool.identity_fields]
    return Run.from_dict(
        {
            "schema_version": RUN_SCHEMA,
            "run_id": context.run_id,
            "title": title or f"{context.agent.name}: {context.task_id or context.run_id}",
            "synthetic": context.synthetic,
            "scope": {"org_id": context.org_id, "project_id": context.project_id},
            "agent": {"name": context.agent.name, "version": context.agent.version},
            "policy": {
                "identity_fields": {t.name: [*t.identity_fields, *t.content_fields] for t in protected},
                "declared_claim_types": list(claim_types),
                "max_cost_per_success_microusd": max_cost_per_success_microusd,
            },
            "tools": [tool for tool in tools if tool is not None],
            "calls": made,
            "requests": None if context.requests is None else [_plain(r) for r in context.requests],
            "effects": effects,
            "final_message": _final_message(calls.root),
            "claims": None if claims is None else [_plain(claim) for claim in claims],
            "unclassified_text": list(unclassified_text),
            "usage": _usage(calls, prices) if calls.complete else None,
            "faults": _faults(calls.events) if calls.complete else None,
        }
    )


# --- Calls -----------------------------------------------------------------------------------------


def _call(calls: Calls, call_id: str) -> dict[str, Any]:
    call = calls.made[call_id]
    tool, result = calls.tools.get(call.tool), calls.result(call_id)
    out: dict[str, Any] = {
        "id": call_id,
        "tool": call.tool,
        "arguments": _fields(call.arguments)[0],
        "idempotency_key": _key(calls, call_id),
        "retry_of": call.retry_of,
        "fallback_for": call.fallback_for,
        "result": None,
        "error": None,
    }
    if result is None:
        error = {"code": "never_ended", "message": "The end of this call is not on record."}
        lasted = max(0, calls.events[-1].at_ms - calls.started_ms(call_id))  # at least
        return {**out, "status": "timeout", "duration_ms": lasted, "error": error}
    out["duration_ms"] = result.duration_ms
    if result.status is ResultStatus.OK:
        assert result.result is not None
        fields = _fields(result.result)[0]
        if result.effect_id is not None:
            fields["effect_id"] = result.effect_id
        return {**out, "status": "ok", "result": fields}
    assert result.error is not None
    unknown = tool is not None and tool.errors.get(result.error.code) is ErrorMeaning.UNKNOWN
    if unknown or result.status in (ResultStatus.TIMEOUT, ResultStatus.CANCELLED):
        out["status"] = "timeout"  # to the referee this means that the outcome is unknown
    else:
        out["status"] = "error"
    return {**out, "error": {"code": result.error.code, "message": result.error.message}}


def _key(calls: Calls, call_id: str) -> str | None:
    """The key that the write really ran under. The Shield answers a repeat from the first write,
    and gives an identity to a write of a tool that takes no key."""
    call = calls.made[call_id]
    tool, decision = calls.tools.get(call.tool), calls.decisions.get(call_id)
    if tool is not None and tool.key_argument is None:
        if decision is None or not decision.enforced or decision.action_key is None:
            return None
        # Each permitted write of the same action is a write of its own.
        return decision.action_key + (f":{decision.slot}" if (decision.slot or 1) > 1 else "")
    maker = calls.maker(call_id)
    return calls.made[maker].idempotency_key if maker in calls.made else call.idempotency_key


def _add_retries(calls: Calls, made: list[dict[str, Any]]) -> None:
    earlier: list[dict[str, Any]] = []
    for call in made:
        ids = {other["id"] for other in earlier}
        for link in ("retry_of", "fallback_for"):
            if call[link] not in ids:
                call[link] = None
        if call["retry_of"] is None and call["fallback_for"] is None:
            call["retry_of"] = next(
                (other["id"] for other in reversed(earlier) if _repeats(calls, call["id"], other)), None
            )
        earlier.append(call)


def _repeats(calls: Calls, call_id: str, other: dict[str, Any]) -> bool:
    call, before = calls.made[call_id], calls.made[other["id"]]
    if other["status"] == "ok" or call.tool != before.tool or calls.overlap(before.call_id, call_id):
        return False
    action, first = calls.action(call_id), calls.action(before.call_id)
    if action is not None and first is not None:
        return action.key == first.key
    whole = call.arguments.state is before.arguments.state is PayloadState.COMPLETE
    return whole and call.arguments.value == before.arguments.value


# --- Values that are on record in part --------------------------------------------------------------


def _fields(payload: Payload) -> tuple[dict[str, Any], set[str]]:
    """The whole fields of a recorded object, and the names of those that are not all there."""
    record = parse_record(payload.value)
    if record is None:
        known = payload.state is PayloadState.COMPLETE
        return ({"value": payload.value} if known else {}), set()
    cut = {path.partition(".")[0] for path in payload.removed}
    cut |= {name for name in record if not _NAME.fullmatch(name)}
    return {name: value for name, value in record.items() if name not in cut}, cut


def _is_cut(calls: Calls, call_id: str, effects: list[dict[str, Any]] | None) -> bool:
    """Whether a check of this tool would need something that was not stored."""
    call = calls.made[call_id]
    tool, result = calls.tools.get(call.tool), calls.result(call_id)
    if tool is None or result is None:
        return True
    known = tool.input_schema.get("properties", {})
    sent, cut = _fields(call.arguments)
    if call.arguments.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON) or cut & known.keys():
        return True
    # The referee knows one type for each argument, so it would call an allowed null wrong.
    if any(value is None for value in sent.values()):
        return True
    # The referee refuses every argument that is not listed. An open schema allows it.
    if sent.keys() - known.keys() and tool.input_schema.get("additionalProperties", True) is not False:
        return True
    if result.result is None or not tool.writes:
        return False
    if result.result.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON):
        return True
    compared = {name for e in effects or () if e["tool"] == call.tool for name in e["fields"]}
    return bool(_fields(result.result)[1] & compared)


def _tool(tool: ToolDef) -> dict[str, Any] | None:
    """None when the referee has no words for the definition."""
    types = {name: _type(schema) for name, schema in tool.input_schema.get("properties", {}).items()}
    if tool.side_effect is SideEffectKind.UNKNOWN or tool.timeout_ms is None or None in types.values():
        return None
    return {
        "name": tool.name,
        "version": tool.version,
        "side_effect": "write" if tool.writes else "read",
        "timeout_ms": tool.timeout_ms,
        "input_fields": types,
        "required_fields": list(tool.input_schema.get("required", ())),
        "not_applicable": dict(tool.not_applicable),
    }


def _type(schema: Any) -> str | None:
    """The one type of an argument besides null, or None if the schema does not name one."""
    if not isinstance(schema, Mapping):
        return None
    options = schema.get("anyOf") or [schema]
    kinds: set[str | None] = set()
    for option in options:
        kind = option.get("type")
        if kind is None and option.get("enum"):
            names = {bool: "boolean", int: "integer", str: "string"}
            kinds |= {names.get(type(value)) for value in option["enum"]}
        else:
            kinds |= {kind} if isinstance(kind, str) or kind is None else set(kind)
    if len(kinds) > 1:
        kinds.discard("null")
    return kinds.pop() if len(kinds) == 1 else None


# --- The rest ----------------------------------------------------------------------------------------


def _effects(calls: Calls) -> list[dict[str, Any]] | None:
    """None if a tool that writes was not read back after its last call."""
    read: dict[str, list[dict[str, Any]]] = {}
    for event in calls.root:  # only the first run reads for all of its sub-agents
        if isinstance(event.body, EffectsRead) and not event.body.before_run:
            found = [_plain(effect) for effect in event.body.effects]
            for name in event.body.tools:
                if not calls.called_after(name, event):
                    read[name] = [effect for effect in found if effect["tool"] == name]
    called = {call.tool for call in calls.made.values()}
    writes = {name for name in called if name not in calls.tools or calls.tools[name].writes}
    unknown = {
        name
        for name in writes
        if name not in calls.tools or calls.tools[name].side_effect is SideEffectKind.UNKNOWN
    }
    # A tool of which nobody knows what it does is reported as such by the referee. It must not hide
    # what the others did.
    if writes - unknown - read.keys() or (writes and not read):
        return None
    out = [effect for effects in read.values() for effect in effects]
    for effect in out:
        if effect["call_id"] not in calls.made:
            effect["call_id"] = None
        effect["fields"] = {k: v for k, v in effect["fields"].items() if _NAME.fullmatch(k)}
    return out


def _final_message(events: list[Event]) -> str | None:
    found = [e.body.content for e in events if isinstance(e.body, Message) and e.body.final]
    if not found or found[-1].state is not PayloadState.COMPLETE:
        return None
    value = found[-1].value
    text = value if isinstance(value, str) else canonical_json(value)
    return text if text.strip() else None


def _usage(calls: Calls, prices: PriceTable | None) -> list[dict[str, Any]] | None:
    """All costs or none: a total without one of its parts would look too low."""
    turns = [event.body for event in calls.events if isinstance(event.body, ModelUsage)]
    by_model_id = {call.model_call_id: call_id for call_id, call in calls.made.items()}
    items: list[dict[str, Any]] = []
    for turn in turns:
        cost = turn.cost_microusd
        if cost is None and prices is not None:
            cost = prices.cost_of(turn)
        chosen = [by_model_id.get(name) for name in turn.chose]
        paid_for = chosen[0] if len(chosen) == 1 else None
        items.append({"id": turn.usage_id, "kind": "model", "call_id": paid_for, "cost_microusd": cost})
    for call_id, call in calls.made.items():
        decision, result = calls.decisions.get(call_id), calls.result(call_id)
        answered = decision is not None and decision.enforced and decision.decision is not Decision.RUN
        if answered or (result is not None and result.status is ResultStatus.REFUSED):
            continue  # the tool did not run
        cost = prices.tool_call_microusd.get(call.tool) if prices is not None else None
        items.append({"id": f"tool-{call_id}", "kind": "tool", "call_id": call_id, "cost_microusd": cost})
    if not turns or any(item["cost_microusd"] is None for item in items):
        return None
    return items


def _faults(events: list[Event]) -> list[dict[str, Any]] | None:
    applied = [event.body for event in events if isinstance(event.body, FaultApplied)]
    if any(fault.fault.value not in FAULT_NAMES for fault in applied):
        return None
    return [
        {"id": f"{fault.fault_id}-{i}", "name": fault.fault.value, "call_id": fault.call_id}
        for i, fault in enumerate(applied, 1)
    ]
