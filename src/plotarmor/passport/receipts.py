"""The receipts of the writes that the Shield let through, from the events of one run."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from plotarmor.contract import Effect
from plotarmor.schema import (
    ActionReceipt,
    ActionState,
    ConfirmedBy,
    ContractError,
    Decision,
    EffectsRead,
    Event,
    EvidenceRef,
    ExternalAction,
    NoIdentity,
    Payload,
    PayloadState,
    RecordType,
    ResultStatus,
    RunStarted,
    ShieldDecision,
    ToolAdded,
    ToolCall,
    ToolDef,
    ToolResult,
    sha256_of,
)
from plotarmor.schema.jsonschema import mismatches, unsupported

_STOPPED = (Decision.REPLAY, Decision.REFUSE_CONFLICT, Decision.REFUSE_UNCERTAIN, Decision.REFUSE_DONE)


def action_receipts(events: Iterable[Event]) -> tuple[ActionReceipt, ...]:
    """One receipt for each permitted write. It is `done` only if the tool or the target system said so:
    a lost answer without a read-back leaves it `uncertain`."""
    events = list(events)
    if not events or not isinstance(events[0].body, RunStarted):
        raise ContractError("events", "must be those of one run, from its start")
    context = events[0].body.context
    tools: dict[str, ToolDef] = {tool.name: tool for tool in events[0].body.tools}
    calls: dict[str, ToolCall] = {}
    results: dict[str, tuple[Event, ToolResult]] = {}
    effects: dict[str, list[tuple[Event, int, Effect]]] = {}  # by the call that made it
    slots: dict[tuple[str, int], list[tuple[Event, ShieldDecision]]] = {}
    for event in events:
        body = event.body
        if isinstance(body, ToolAdded):
            tools[body.tool.name] = body.tool
        elif isinstance(body, ToolCall):
            calls[body.call_id] = body
        elif isinstance(body, ToolResult):
            results[body.call_id] = (event, body)
        elif isinstance(body, EffectsRead):
            for i, effect in enumerate(body.effects):
                if effect.call_id is not None:
                    effects.setdefault(effect.call_id, []).append((event, i, effect))
        elif isinstance(body, ShieldDecision) and body.action_key is not None and body.slot is not None:
            slots.setdefault((body.action_key, body.slot), []).append((event, body))

    out = []
    for (key, slot), decisions in slots.items():
        ran = [body.call_id for _, body in decisions if body.decision is Decision.RUN]
        ran = [call_id for call_id in dict.fromkeys(ran) if call_id in calls and calls[call_id].tool in tools]
        if not ran:
            continue  # another run made this write, and has its receipt
        call = calls[ran[-1]]
        arguments = call.arguments.value
        if not isinstance(arguments, dict):
            continue
        try:
            action = next(
                item for item in ExternalAction.items_of(context, tools[call.tool], arguments) if item.key == key
            )
        except (NoIdentity, StopIteration):
            continue  # the identity was redacted, so nothing can be said about it
        stopped = tuple(b.call_id for _, b in decisions if b.enforced and b.decision in _STOPPED)
        state, effect_id, confirmed = ActionState.UNCERTAIN, None, None
        refs = [_cite(event, "body") for event, _ in decisions]
        for call_id in ran:
            found_entry = _effect_for(action, effects.get(call_id, ()))
            if found_entry is not None:
                event, i, found_effect = found_entry
                state, effect_id, confirmed = ActionState.DONE, found_effect.id, ConfirmedBy.READ_BACK
                refs.append(_cite(event, f"body.effects.{i}"))
            elif state is not ActionState.DONE and (found := results.get(call_id)) is not None:
                if _says_so(action, tools[call.tool], found[1]):
                    state, effect_id, confirmed = ActionState.DONE, found[1].effect_id, ConfirmedBy.RESPONSE
                    refs.append(_cite(found[0], "body"))
        out.append(
            ActionReceipt(
                f"action-receipt-{sha256_of([context.run_id, key, slot])[:32]}", context.run_id, action, slot,
                state, tuple(ran), stopped, events[-1].at_ms or 0, effect_id, confirmed, None, tuple(refs),
            )
        )  # fmt: skip
    return tuple(out)


def _effect_for(
    action: ExternalAction, effects: Iterable[tuple[Event, int, Effect]]
) -> tuple[Event, int, Effect] | None:
    for event, index, effect in effects:
        if all(name in effect.fields and action.fits_answer(effect.fields) for name in action.identity):
            return event, index, effect
    return None


def _item_result(action: ExternalAction, tool: ToolDef, result: ToolResult) -> ToolResult:
    if tool.batch is None or result.result is None or not isinstance(result.result.value, dict):
        return result
    items = result.result.value.get(tool.batch.results_field)
    if not isinstance(items, list):
        return result
    found = next(
        (
            item
            for item in items
            if isinstance(item, dict)
            and all(name in item and action.fits_answer({name: item[name]}) for name in action.identity)
        ),
        None,
    )
    return result if found is None else replace(result, result=Payload.of(found, tool.redact))
def _says_so(action: ExternalAction, tool: ToolDef, result: ToolResult) -> bool:
    """As the Shield sees it: an answer about another thing proves no write, nor does one without the id that
    the tool promises, or one that only accepts a job. What was not recorded may name another thing."""
    result = _item_result(action, tool, result)
    if tool.job is not None or result.status is not ResultStatus.OK:
        return False
    schema, answer = tool.output_schema, result.result
    if answer is None or not all(map(answer.has, action.identity)) or not action.fits_answer(answer.value):
        return False
    if schema is not None:
        if answer is None or unsupported(schema) or mismatches(schema, answer.value):
            return False
        # A redacted id need not hide the status. Only a simple object schema lets us rule out
        # constraints on missing values without seeing them.
        if not answer.has() and not (
            answer.state is PayloadState.REDACTED
            and isinstance(answer.value, dict)
            and schema.keys() <= {"type", "required", "properties"}
            and all(answer.has(field) for field in schema.get("properties", {}))
        ):
            return False
    return tool.effect_id_field is None or result.effect_id is not None or result.effect_hidden


def _cite(event: Event, path: str) -> EvidenceRef:
    return EvidenceRef.to(event.run_id, RecordType.EVENT, str(event.seq), event.to_dict(), path)
