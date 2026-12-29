"""Turns the stored events of a run into the `Run` that the referee checks.

docs/architecture.md has the table that this follows. What is not on record stays missing: the
referee then says `not_assessed`. The referee has no word for a value that was recorded in part, so
the definition of such a tool is left out, and its checks are `not_assessed` too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from plotarmor.contract import FAULT_NAMES, RUN_SCHEMA, Claim, Run, _plain, canonical_json
from plotarmor.runtime.effects import Calls
from plotarmor.runtime.payloads import record_of
from plotarmor.schema import (
    FAULT_ERRORS,
    ContractError,
    Decision,
    EffectsRead,
    ErrorMeaning,
    Event,
    FaultApplied,
    FaultKind,
    Message,
    ModelUsage,
    Payload,
    PayloadState,
    PriceTable,
    ResultStatus,
    RunEnded,
    ShieldDecision,
    SideEffectKind,
    ToolDef,
)
from plotarmor.schema.inputs import price_at

_NAME = re.compile(r"[A-Za-z0-9_-]+")  # the names that the referee can cite


def to_run(
    events: Iterable[Event],
    *,
    claim_types: Sequence[str] = (),
    max_cost_per_success_microusd: int | None = None,
    max_identical_reads: int | None = None,
    prices: PriceTable | Iterable[PriceTable] | None = None,
    claims: Sequence[Claim] | None = None,
    unclassified_text: Sequence[str] = (),
    title: str | None = None,
    earlier: Iterable[Event] = (),
    worded_by_agent: Mapping[str, Sequence[str] | str] | None = None,
) -> Run:
    """`events` are those of one run and its sub-agents, as `armor.read` returns them.

    `claim_types` and the cost limit are the owner's policy. Of several `prices`, the one that applied
    at the time of the call or turn counts. `claims` and `unclassified_text` come
    from the lane that reads the final message; None means that nobody read it. `earlier` holds the
    other runs that made a write which this one was answered with, as `armor.read_earlier` returns
    them. Without them nothing shows who made that write."""
    calls = Calls(events)
    others = _Earlier(calls, earlier)
    tables = [prices] if isinstance(prices, PriceTable) else list(prices or ())
    context = calls.context
    effects = _effects(calls) if calls.complete else None
    made = [_call(calls, others, call_id) for call_id in calls.ordered_call_ids()]
    _add_retries(calls, made)
    cut = {call["tool"] for call in made if _not_stored(calls, call["id"], effects) is not None}
    tools = [_tool(tool) for tool in calls.tools.values() if tool.name not in cut]
    definitions = _with_worded(calls.tools, worded_by_agent)
    protected = [tool for tool in definitions.values() if tool.identity_fields]
    worded = {
        tool.name: list(tool.worded_by_agent)
        for tool in definitions.values()
        if tool.worded_by_agent
    } or None
    return Run.from_dict(
        {
            "schema_version": RUN_SCHEMA,
            "run_id": context.run_id,
            "title": title or f"{context.agent.name}: {context.task_id or context.run_id}",
            "synthetic": context.synthetic,
            "scope": {"org_id": context.org_id, "project_id": context.project_id},
            "agent": {"name": context.agent.name, "version": context.agent.version},
            "policy": {
                "identity_fields": {
                    t.name: [
                        *(
                            name
                            for name in (*t.identity_fields, *t.content_fields)
                            if name not in t.worded_by_agent
                        ),
                    ]
                    for t in protected
                },
                "worded_by_agent": worded,
                "declared_claim_types": list(claim_types),
                "max_cost_per_success_microusd": max_cost_per_success_microusd,
                "max_identical_reads": max_identical_reads,
            },
            "tools": [tool for tool in tools if tool is not None],
            "calls": made,
            "requests": None if context.requests is None else [_plain(r) for r in context.requests],
            "effects": effects,
            "final_message": _final_message(calls.root),
            "claims": None if claims is None else [_plain(claim) for claim in claims],
            "unclassified_text": list(unclassified_text),
            "usage": _usage(calls, tables) if calls.complete else None,
            "faults": _faults(calls) if calls.complete else None,
            "order_unknown": tuple(sorted(calls.order_unknown_tools)),
        }
    )


def _with_worded(
    definitions: Mapping[str, ToolDef],
    overrides: Mapping[str, Sequence[str] | str] | None,
) -> dict[str, ToolDef]:
    """Apply check-time worded fields to stored definitions without changing their events."""
    found = dict(definitions)
    if overrides is None:
        return found
    for name, fields in overrides.items():
        if name not in found:
            continue
        names = (fields,) if isinstance(fields, str) else tuple(fields)
        try:
            found[name] = replace(found[name], worded_by_agent=names)
        except ContractError as exc:
            raise ContractError(f"worded_by_agent.{name}", exc.message) from None
    return found


class GapKind(StrEnum):
    NOT_ENDED = "not_ended"  # the end of a run is not on record
    INCOMPLETE = "incomplete"  # events were lost, came after the end, or are of a sub-agent alone
    UNDECLARED = "undeclared"  # nobody said if the tool writes
    TWO_DEFINITIONS = "two_definitions"
    UNTYPED = "untyped"  # `names` are arguments without one JSON type
    NOT_STORED = "not_stored"  # `names` are arguments or results that a check needs
    NO_READ_BACK = "no_read_back"  # the tool writes, and nothing can list what it wrote
    UNKNOWN_ORDER = "unknown_order"  # a needed cross-run order is not recorded
    NOT_READ = "not_read"  # it can, but no reading after the last call is on record


@dataclass(frozen=True, slots=True)
class Gap:
    """Why `to_run` had to leave something out, so that a person can be told what to do about it."""

    kind: GapKind
    tool: str | None = None
    names: tuple[str, ...] = ()


def find_gaps(events: Iterable[Event]) -> tuple[Gap, ...]:
    calls = Calls(events)
    out: list[Gap] = []
    if not calls.complete:
        ended = {event.run_id for event in calls.events if isinstance(event.body, RunEnded)}
        whole = ended >= {event.run_id for event in calls.events}
        out.append(Gap(GapKind.INCOMPLETE if whole else GapKind.NOT_ENDED))
    read = _readings(calls)
    effects = _effects(calls) if calls.complete else None
    for name in dict.fromkeys(call.tool for call in calls.made.values()):
        tool = calls.tools.get(name)
        if tool is None:
            out.append(Gap(GapKind.TWO_DEFINITIONS, name))
            continue
        if tool.side_effect is SideEffectKind.UNKNOWN:
            out.append(Gap(GapKind.UNDECLARED, name))
        elif tool.writes and name not in read:
            if name in calls.order_unknown_tools:
                out.append(Gap(GapKind.UNKNOWN_ORDER, name))
            else:
                out.append(Gap(GapKind.NO_READ_BACK if tool.read_back is None else GapKind.NOT_READ, name))
        untyped = tuple(argument for argument, kind in _types(tool).items() if kind is None)
        if untyped:
            out.append(Gap(GapKind.UNTYPED, name, untyped))
        ids = [call_id for call_id, call in calls.made.items() if call.tool == name]
        missing = {field for call_id in ids for field in _not_stored(calls, call_id, effects) or ()}
        if missing:
            out.append(Gap(GapKind.NOT_STORED, name, tuple(sorted(missing))))
    return tuple(out)


# --- Calls -----------------------------------------------------------------------------------------


class _Earlier:
    """Other runs of the same work, each on its own."""

    def __init__(self, calls: Calls, events: Iterable[Event]) -> None:
        self._work = calls.context
        self._events: dict[str, list[Event]] = {}
        self._calls: dict[str, Calls | None] = {}
        for event in events:
            if (event.org_id, event.project_id) != (self._work.org_id, self._work.project_id):
                raise ContractError("earlier", "are from another organization or project")
            self._events.setdefault(event.run_id, []).append(event)

    def write(self, decision: ShieldDecision | None, tool: str) -> dict[str, Any] | None:
        """The call that made the write, if it is on record and belongs to the same work."""
        if decision is None or decision.ran_as is None or decision.ran_in_run not in self._events:
            return None
        run_id = decision.ran_in_run
        if run_id not in self._calls:
            try:
                self._calls[run_id] = Calls(self._events[run_id])
            except ContractError:  # its start is not on record
                self._calls[run_id] = None
        calls = self._calls[run_id]
        if calls is None or calls.context.work_id != self._work.work_id:
            return None
        call = calls.made.get(decision.ran_as)
        if call is None or call.tool != tool:
            return None
        return {
            "run_id": run_id,
            "call_id": call.call_id,
            "arguments": _fields(call.arguments)[0],
            "idempotency_key": _key(calls, call.call_id),
        }


def _call(calls: Calls, others: _Earlier, call_id: str) -> dict[str, Any]:
    call = calls.made[call_id]
    tool, result = calls.tools.get(call.tool), calls.result(call_id)
    arguments, omitted_arguments = _fields(call.arguments)
    out: dict[str, Any] = {
        "id": call_id,
        "tool": call.tool,
        "arguments": arguments,
        "idempotency_key": _key(calls, call_id),
        "retry_of": call.retry_of,
        "fallback_for": call.fallback_for,
        "result": None,
        "error": None,
        "extra_effect_ids": list(calls.extra.get(call_id, ())),
        "shield_ms": calls.shield_ms(call_id),
        "action_key": _action_key(calls, call_id),
    }
    if result is None:
        begun, last = calls.started_ms(call_id), calls.events[-1].at_ms
        lasted = None if begun is None or last is None else max(0, last - begun)  # at least
        return {**out, "status": "never_ended", "duration_ms": lasted}
    out["duration_ms"] = result.duration_ms
    if result.status is ResultStatus.OK:
        assert result.result is not None
        fields, omitted = _fields(result.result)
        if tool is not None and not tool.writes:
            out["incomplete_read"] = not call.arguments.has() or not result.result.has() or bool(omitted_arguments or omitted)
        if (effect_id := result.effect_id or calls.hidden_effect_id(call_id)) is not None:
            fields["effect_id"] = effect_id
        out |= {"status": "ok", "result": fields}
        if calls.maker(call_id) not in calls.made:
            out["answered_from"] = others.write(calls.replay(call_id), call.tool)
            if out["answered_from"] is not None:
                out["idempotency_key"] = out["answered_from"]["idempotency_key"]
        return out
    assert result.error is not None
    code = result.error.code
    unknown = (tool.errors if tool is not None else {}).get(code, FAULT_ERRORS.get(code)) is ErrorMeaning.UNKNOWN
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


def _action_key(calls: Calls, call_id: str) -> str | None:
    """Only for a write that the Shield let run: it knew then that no earlier call of this action had
    an effect that is not accounted for. In observe mode it decides nothing."""
    decision = calls.decisions.get(call_id)
    if decision is None or not decision.enforced or decision.decision is not Decision.RUN:
        return None
    return decision.action_key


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
    if (
        other["status"] == "ok"
        or call.tool != before.tool
        or not calls.began_before(other["id"], call_id)
        or calls.overlap(before.call_id, call_id)
    ):
        return False
    action, first = calls.action(call_id), calls.action(before.call_id)
    if action is not None and first is not None:
        return action.key == first.key
    whole = call.arguments.state is before.arguments.state is PayloadState.COMPLETE
    return whole and call.arguments.value == before.arguments.value


# --- Values that are on record in part --------------------------------------------------------------


def _fields(payload: Payload) -> tuple[dict[str, Any], set[str]]:
    """The whole fields of a recorded object, and the names of those that are not all there."""
    record = record_of(payload)
    if record is None:
        return ({"value": payload.value} if payload.has() else {}), set()
    whole = {k: v for k, v in record.value.items() if record.has(k) and _NAME.fullmatch(k)}
    gaps = {path.partition(".")[0] for path in record.removed}
    return whole, (record.value.keys() | gaps) - whole.keys()


def _not_stored(
    calls: Calls, call_id: str, effects: list[dict[str, Any]] | None
) -> tuple[str, ...] | None:
    """The arguments and results that a check of this tool would need and that are not on record in a
    form that the referee can use. None if nothing is missing."""
    call = calls.made[call_id]
    tool, result = calls.tools.get(call.tool), calls.result(call_id)
    if tool is None:
        return ()
    known = tool.input_schema.get("properties", {})
    sent = _fields(call.arguments)[0]
    nobody_knows_where = not call.arguments.has() and not call.arguments.removed
    if nobody_knows_where:
        return tuple(known)
    missing = {name for name in known if not call.arguments.has(name)}
    # The referee knows one type for each argument, so it would call an allowed null wrong.
    missing |= {name for name, value in sent.items() if value is None}
    # The referee refuses every argument that is not listed. An open schema allows it.
    if tool.input_schema.get("additionalProperties", True) is not False:
        missing |= sent.keys() - known.keys()
    if result is not None and result.result is not None and tool.writes:
        if result.result.value is None and not result.result.has():
            return (*sorted(missing), "the result")
        compared = {name for e in effects or () if e["tool"] == call.tool for name in e["fields"]}
        missing |= _fields(result.result)[1] & compared
    return tuple(sorted(missing)) or None


def _tool(tool: ToolDef) -> dict[str, Any] | None:
    """None when the referee has no words for the definition."""
    types = _types(tool)
    if tool.side_effect is SideEffectKind.UNKNOWN or None in types.values():
        return None
    return {
        "name": tool.name,
        "version": tool.version,
        "side_effect": "write" if tool.writes else "read",
        "timeout_ms": tool.timeout_ms,
        "input_fields": types,
        "required_fields": list(tool.input_schema.get("required", ())),
        "not_applicable": dict(tool.not_applicable),
        "status": None if tool.status is None else tool.status.to_dict(),
    }


def _types(tool: ToolDef) -> dict[str, str | None]:
    return {name: _type(schema) for name, schema in tool.input_schema.get("properties", {}).items()}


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


def _readings(calls: Calls) -> dict[str, list[dict[str, Any]]]:
    """For each tool that was read back after its last call, what was found."""
    read: dict[str, list[dict[str, Any]]] = {}
    for event in calls.root:  # only the first run reads for all of its sub-agents
        if isinstance(event.body, EffectsRead):
            found = [_plain(effect) for effect in event.body.effects]
            for name in event.body.tools:
                if not calls.order.valid_reading(event) or calls.order_unknown_after(name, event):
                    calls.order_unknown_tools.add(name)
                if not calls.called_after(name, event):
                    read[name] = [effect for effect in found if effect["tool"] == name]
    return read


def _effects(calls: Calls) -> list[dict[str, Any]] | None:
    """None if a tool that writes was not read back after its last call."""
    read = _readings(calls)
    called = {call.tool for call in calls.made.values()}
    writes = {name for name in called if name not in calls.tools or calls.tools[name].writes}
    unknown = {
        name
        for name in writes
        if name not in calls.tools or calls.tools[name].side_effect is SideEffectKind.UNKNOWN
    }
    # A tool of which nobody knows what it does is reported as such by the referee. It must not hide
    # what the others did.
    # An unknown order is conflicting evidence, not an empty target system.
    if calls.order_unknown_tools & writes:
        return None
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


def _usage(calls: Calls, tables: list[PriceTable]) -> list[dict[str, Any]] | None:
    """All costs or none: a total without one of its parts would look too low."""
    turns = [(event.at_ms, event.body) for event in calls.events if isinstance(event.body, ModelUsage)]
    by_model_id = {call.model_call_id: call_id for call_id, call in calls.made.items()}
    items: list[dict[str, Any]] = []
    for at_ms, turn in turns:
        cost, prices = turn.cost_microusd, price_at(tables, at_ms)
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
        prices = price_at(tables, calls.started_ms(call_id))
        cost = prices.tool_call_microusd.get(call.tool) if prices is not None else None
        items.append({"id": f"tool-{call_id}", "kind": "tool", "call_id": call_id, "cost_microusd": cost})
    if not turns or any(item["cost_microusd"] is None for item in items):
        return None
    return items


def _faults(calls: Calls) -> list[dict[str, Any]] | None:
    applied = [event.body for event in calls.events if isinstance(event.body, FaultApplied)]
    if any(fault.fault.value not in FAULT_NAMES for fault in applied):
        return None
    return [
        {
            "id": f"{fault.fault_id}-{i}",
            "name": fault.fault.value,
            "call_id": fault.call_id,
            "executions": fault.executions,
            "effect_ids": fault.details.get("effect_ids", []),
            "hidden_error": fault.details.get("hidden_error"),
            **_waited(calls, fault),
        }
        for i, fault in enumerate(applied, 1)
    ]


def _waited(calls: Calls, fault: FaultApplied) -> dict[str, int | None]:
    """After a rate limit: how long it was until the next call reached this tool."""
    told, ended = fault.details.get("retry_after_ms"), calls.ended_ms(fault.call_id)
    if fault.fault is not FaultKind.RATE_LIMIT or told is None or ended is None:
        return {}
    tool = calls.made[fault.call_id].tool
    later = [
        reached - ended
        for call_id, call in calls.made.items()
        if call.tool == tool
        and call_id != fault.call_id
        and not calls.began_before(call_id, fault.call_id)
        and not calls.overlap(fault.call_id, call_id)
        and (reached := calls.reached_ms(call_id)) is not None
    ]
    return {"retry_after_ms": told, "retried_after_ms": max(0, min(later)) if later else None}
