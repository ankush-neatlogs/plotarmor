"""Reads back what a run did to the target system, and finds the call behind each effect."""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import replace
from functools import cached_property
from typing import Any
from weakref import WeakValueDictionary

from plotarmor.contract import Effect
from plotarmor.interfaces import Do, Flow, FoundEffect, Sleep, Tool
from plotarmor.runtime.order import Order
from plotarmor.runtime.payloads import is_secret, payload
from plotarmor.schema import (
    ContractError,
    Decision,
    Delegation,
    EffectsBefore,
    EffectsRead,
    ErrorMeaning,
    Event,
    ExternalAction,
    FaultApplied,
    NoIdentity,
    PayloadState,
    ResultStatus,
    RunContext,
    RunEnded,
    RunStarted,
    ShieldDecision,
    ToolAdded,
    ToolCall,
    ToolDef,
    ToolResult,
)


class EffectNames:
    """Keep hidden effect IDs in memory. All helpers of one work use the same names."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._names: dict[tuple[str, str], str] = {}
        self._originals: dict[tuple[str, str], str] = {}
        self._values: dict[str, set[str]] = {}

    def remember(self, tool: ToolDef, value: Any) -> None:
        if not _hidden_id(tool) or not isinstance(value, (str, int)) or isinstance(value, bool):
            return
        with self._lock:
            self._values.setdefault(tool.name, set()).add(str(value))

    def known(self, tool: ToolDef) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._values.get(tool.name, ()))

    def stored_id(self, tool: ToolDef, effect_id: str) -> str:
        if not _hidden_id(tool):
            return effect_id
        with self._lock:
            key = tool.name, effect_id
            if key not in self._names:
                name = f"hidden-{len(self._names) + 1}"
                self._names[key] = name
                self._originals[tool.name, name] = effect_id
            return self._names[key]

    def restore_before(self, calls: Calls, tool: ToolDef) -> bool:
        if not _hidden_id(tool) or tool.name not in calls.before:
            return True
        with self._lock:
            ids = calls.before[tool.name]
            if any((tool.name, name) not in self._originals for name in ids):
                return False
            calls.before[tool.name] = frozenset(self._originals[tool.name, name] for name in ids)
        return True


def _hidden_id(tool: ToolDef) -> bool:
    field = tool.effect_id_field
    return field is not None and (field in tool.redact or is_secret(field))


_effect_names: WeakValueDictionary[tuple[str, str, str], EffectNames] = WeakValueDictionary()
_effect_names_lock = threading.Lock()


def effect_names(context: RunContext) -> EffectNames:
    """The process-local names disappear when the last run of this work is released."""
    key = context.org_id, context.project_id, context.root_run_id or context.run_id
    with _effect_names_lock:
        return _effect_names.setdefault(key, EffectNames())


class Calls:
    """The calls of a run and of its sub-agents, with everything that is on record about each.

    `events` may come from several runs of one delegation chain. `root` is the first of these runs.
    """

    def __init__(self, events: Iterable[Event]) -> None:
        runs = _by_run(events)
        starts = {run_id: _start(mine) for run_id, mine in runs.items()}
        roots = [i for i, start in starts.items() if start.context.parent_run_id not in runs]
        if len(roots) != 1:
            raise ContractError("events", "must be from one run and its sub-agents")
        self.root = runs[roots[0]]
        self.context = starts[roots[0]].context
        self.events = _in_order(runs.values())
        self.order = Order(self.events)
        self.complete = _is_complete(runs, self.context)
        self.tools = _definitions(self.events)
        self.made: dict[str, ToolCall] = {}
        self._results: dict[str, ToolResult] = {}
        self.decisions: dict[str, ShieldDecision] = {}
        self._started: dict[str, tuple[int, Event]] = {}
        self._ended: dict[str, tuple[int, Event]] = {}
        self.before: dict[str, frozenset[str]] = {}  # tool -> effects that were there before the run
        self._actions: dict[str, ExternalAction | None] = {}
        self.faults: dict[str, list[FaultApplied]] = {}  # the planned faults that each call met
        self._let_run: dict[str, Event] = {}  # when the Shield let a write go on to the tool
        looked: dict[str, Event] = {}  # the reading behind each entry of `before`
        self.extra: dict[str, tuple[str, ...]] = {}  # effects that the Shield found and cannot explain
        self.order_unknown_tools: set[str] = set()
        for i, event in enumerate(self.events):
            body = event.body
            if isinstance(body, ToolCall):
                self.made[body.call_id] = body
                self._started[body.call_id] = (i, event)
                self._actions[body.call_id] = self._action(body, starts[event.run_id].context)
            elif isinstance(body, ToolResult):
                self._results[body.call_id] = body
                self._ended[body.call_id] = (i, event)
            elif isinstance(body, ShieldDecision):
                self.decisions[body.call_id] = body
                known = self.extra.get(body.call_id, ())
                self.extra[body.call_id] = tuple(dict.fromkeys((*known, *body.extra_effect_ids)))
                if body.enforced and body.decision is Decision.RUN:
                    self._let_run[body.call_id] = event
            elif isinstance(body, FaultApplied):
                self.faults.setdefault(body.call_id, []).append(body)
            elif isinstance(body, EffectsBefore) and event.run_id == roots[0]:
                called = {call.tool for call in self.made.values()}
                for name in set(body.tools) - called:
                    self.before[name] = frozenset(e.id for e in body.effects if e.tool == name)
                    looked[name] = event
        for name, event in looked.items():
            # A call in the same millisecond may have been first, and then its write is not older than the run.
            if not all(self.order.before(event, call) for call in self._calls_of(name)):
                del self.before[name]

    @cached_property
    def requested(self) -> frozenset[str]:
        """The keys of the actions that were asked for."""
        keys = set()
        for request in self.context.requests or ():
            if request.tool in self.tools:
                try:
                    keys.add(ExternalAction.of(self.context, self.tools[request.tool], request.fields).key)
                except NoIdentity:
                    continue
        return frozenset(keys)

    def started_ms(self, call_id: str) -> int | None:
        """None for an imported record without times, as is `ended_ms`."""
        return self._started[call_id][1].at_ms

    def ended_ms(self, call_id: str) -> int | None:
        return self._ended[call_id][1].at_ms if call_id in self._ended else None

    def reached_ms(self, call_id: str) -> int | None:
        """When the call reached the tool, or what stands in for it. None if the Shield answered or
        refused it, or no time is on record."""
        decision = self.decisions.get(call_id)
        if decision is not None and decision.enforced and decision.decision is not Decision.RUN:
            return None
        return self._let_run[call_id].at_ms if call_id in self._let_run else self.started_ms(call_id)

    def shield_ms(self, call_id: str) -> int | None:
        """How long the Shield held the call: all of it, if it answered or refused."""
        decision, result, begun = self.decisions.get(call_id), self.result(call_id), self.started_ms(call_id)
        if decision is None or not decision.enforced or result is None or result.duration_ms is None:
            return None
        if decision.decision is not Decision.RUN:
            return result.duration_ms
        reached = self.reached_ms(call_id)
        if begun is None or reached is None:
            return None
        return min(max(0, reached - begun), result.duration_ms)

    def _calls_of(self, tool: str) -> list[Event]:
        return [self._started[call_id][1] for call_id, call in self.made.items() if call.tool == tool]

    def called_after(self, tool: str, event: Event) -> bool:
        """The run or a sub-agent called the tool after this event, or its order is unknown."""
        return any(self.order.relation(call, event) is not True for call in self._calls_of(tool))

    def called_in_the_moment_of(self, tool: str, event: Event) -> bool:
        """Whether the order of this reading and a call is unknown."""
        return self.order_unknown_after(tool, event)

    def order_unknown_after(self, tool: str, event: Event) -> bool:
        return any(self.order.relation(call, event) is None for call in self._calls_of(tool))

    def began_before(self, first: str, second: str) -> bool:
        return self.order.before(self._started[first][1], self._started[second][1])

    def ordered_call_ids(self) -> list[str]:
        """Return calls in a stable order that honors every proven relation."""
        remaining = list(self.made)
        out: list[str] = []
        while remaining:
            next_id = next(
                (
                    call_id
                    for call_id in remaining
                    if not any(
                        self.order.before(self._started[other][1], self._started[call_id][1])
                        for other in remaining
                        if other != call_id
                    )
                ),
                remaining[0],
            )
            remaining.remove(next_id)
            out.append(next_id)
        return out

    def overlap(self, earlier: str, later: str) -> bool:
        """Whether the record does not prove that the later call began after the earlier ended."""
        return earlier in self._ended and self.order.relation(
            self._started[later][1], self._ended[earlier][1]
        ) is None

    def action(self, call_id: str) -> ExternalAction | None:
        """What the call wanted to write, if its arguments are on record and say so."""
        return self._actions[call_id]

    def result(self, call_id: str) -> ToolResult | None:
        return self._results.get(call_id)

    def maker(self, call_id: str) -> str:
        """The call that made the write which this call reports. After a replay it is another one,
        and it may be in a run that is not here."""
        decision = self.replay(call_id)
        return call_id if decision is None else decision.ran_as or ""

    def replay(self, call_id: str) -> ShieldDecision | None:
        decision = self.decisions.get(call_id)
        answered = decision is not None and decision.enforced and decision.decision is Decision.REPLAY
        return decision if answered else None

    def did_not_run(self, call_id: str) -> bool:
        """A planned fault stopped the call before the tool, so what it seems to be does not matter."""
        met = self.faults.get(call_id, ())
        return bool(met) and all(fault.executions == 0 for fault in met)

    def told(self, call_id: str) -> tuple[str, ...]:
        """The effects that the tool reported for this call. A planned fault may have hidden or changed
        the result, and then only its event has the tool's own word."""
        for fault in self.faults.get(call_id, ()):
            ids = fault.details.get("effect_ids")
            if isinstance(ids, list):
                return tuple(str(effect_id) for effect_id in ids)
        result = self.result(call_id)
        return () if result is None or result.effect_id is None else (result.effect_id,)

    def hidden_effect_id(self, call_id: str) -> str | None:
        """The stored name of a hidden ID, only when one current effect is attributed to its maker."""
        result = self.result(call_id)
        if result is None or not result.effect_hidden:
            return None
        tool = self.made[call_id].tool
        for event in reversed(self.root):
            body = event.body
            if not isinstance(body, EffectsRead) or tool not in body.tools:
                continue
            if not self.order.valid_reading(event) or self.called_after(tool, event):
                return None
            ids = {e.id for e in body.effects if e.tool == tool and e.call_id == self.maker(call_id)}
            return next(iter(ids)) if len(ids) == 1 else None
        return None

    def may_have_written(self, call_id: str) -> bool:
        """It reached the tool, or may have, and nothing says what it wrote."""
        result, decision = self.result(call_id), self.decisions.get(call_id)
        if self.did_not_run(call_id) or self.told(call_id):
            return False
        if decision is not None and decision.enforced and decision.decision is not Decision.RUN:
            return False
        if result is None:
            return True
        if result.status is ResultStatus.REFUSED:
            return False
        if result.status is ResultStatus.OK:
            return True
        tool = self.tools.get(self.made[call_id].tool)
        code = result.error.code if result.error else ""
        return tool is None or tool.errors.get(code) is not ErrorMeaning.NO_EFFECT

    def _action(self, call: ToolCall, context: RunContext) -> ExternalAction | None:
        tool = self.tools.get(call.tool)
        arguments = call.arguments.value
        if tool is None or not isinstance(arguments, dict):
            return None
        needed = {*tool.identity_fields, *tool.content_fields}
        if not all(call.arguments.has(name) for name in needed):
            return None
        try:
            return ExternalAction.of(context, tool, arguments)
        except NoIdentity:
            return None


def _definitions(events: Iterable[Event]) -> dict[str, ToolDef]:
    """By name. Two tools under one name are both left out: nobody knows which one a call meant."""
    found: dict[str, ToolDef] = {}
    twice = set()
    for event in events:
        body = event.body
        added = body.tools if isinstance(body, RunStarted) else ()
        for tool in (body.tool,) if isinstance(body, ToolAdded) else added:
            if found.setdefault(tool.name, tool) != tool:
                twice.add(tool.name)
    return {name: tool for name, tool in found.items() if name not in twice}


def _by_run(events: Iterable[Event]) -> dict[str, list[Event]]:
    runs: dict[str, list[Event]] = {}
    scopes = set()
    for event in events:
        runs.setdefault(event.run_id, []).append(event)
        scopes.add((event.org_id, event.project_id))
    if len(scopes) > 1:
        raise ContractError("events", "are from more than one project")
    for run_id, mine in runs.items():
        mine.sort(key=lambda event: event.seq)
        if len({event.seq for event in mine}) != len(mine):
            raise ContractError("events", f"of {run_id} have two with the same number")
    return runs


def _start(events: list[Event]) -> RunStarted:
    if not isinstance(events[0].body, RunStarted):
        raise ContractError("events", f"do not have the start of {events[0].run_id}")
    return events[0].body


def _in_order(runs: Iterable[list[Event]]) -> list[Event]:
    """Return a deterministic list. Verdict code asks `Order` before it infers anything from it."""
    return [event for mine in runs for event in mine]


def _is_complete(runs: dict[str, list[Event]], first: RunContext) -> bool:
    """Every event of the whole work is here. A sub-agent alone shows only a part of the work, and
    what was asked for is about all of it."""
    if first.parent_run_id is not None:
        return False
    for events in runs.values():
        end = next((i for i, event in enumerate(events) if isinstance(event.body, RunEnded)), None)
        body = None if end is None else events[end].body
        if end is None or not isinstance(body, RunEnded) or body.lost_events or events[-1].seq != len(events):
            return False
        # Only a reading may follow. After anything else the run had not ended, whatever it says.
        if not all(isinstance(event.body, EffectsRead) for event in events[end + 1 :]):
            return False
    named = {
        event.body.child_run_id
        for mine in runs.values()
        for event in mine
        if isinstance(event.body, Delegation)
    }
    return named <= runs.keys()


def requested(context: RunContext, tools: Mapping[str, Tool]) -> dict[str, list[dict[str, Any]]]:
    """The identities to look at before the run, for each tool that was asked for and has a read-back."""
    out: dict[str, list[dict[str, Any]]] = {}
    for request in context.requests or ():
        tool = tools.get(request.tool)
        if tool is not None and tool.read_back is not None:
            identity = {name: request.fields.get(name) for name in tool.definition.identity_fields}
            if None not in identity.values() and identity not in out.setdefault(request.tool, []):
                out[request.tool].append(identity)
    return {name: identities for name, identities in out.items() if identities}


def reading_before(tool: Tool, identities: list[dict[str, Any]], names: EffectNames) -> Flow:
    """What the target system holds now. An effect that is not in it and shows up later is new."""
    assert tool.read_back is not None
    found: dict[str, Effect] = {}
    for identity in identities:
        for effect in (yield Do(tool.read_back, (identity,))):
            known = _effect(tool.definition, effect)
            found[effect.effect_id] = _stored(tool.definition, known, names, strict=False)  # its id is enough
    return EffectsBefore((tool.definition.name,), tuple(found.values()))


def seen_in(events: Iterable[Event]) -> dict[str, int]:
    """The number of the last event of each run."""
    last: dict[str, int] = {}
    for event in events:
        last[event.run_id] = max(event.seq, last.get(event.run_id, 0))
    return last


def reading(
    events: Iterable[Event], tools: Mapping[str, Tool], unseen: Iterable[str] = (), *, names: EffectNames
) -> Flow:
    """Read back every write tool that the run called, and return an EffectsRead.

    A tool is left out when it cannot be read, or when an effect may be older than this work: that
    is missing evidence, not "no effects". Yields the steps, so that one text serves sync and async.
    What was there before is not known for `unseen`: another system was looked at. `events` must be those that
    are on record now: a call that is not among them is one that this reading may have missed.
    """
    calls = Calls(events)
    for name in unseen:
        calls.before.pop(name, None)
    read_tools: list[str] = []
    effects: list[Effect] = []
    for name in dict.fromkeys(call.tool for call in calls.made.values()):
        tool = tools.get(name)
        if tool is None or tool.read_back is None or name not in calls.tools:
            continue
        if not names.restore_before(calls, tool.definition):
            continue
        identities = _identities(calls, tool.definition)
        if identities is None:
            continue
        yield Sleep(max(0.0, _settled_at(calls, tool.definition) / 1000 - time.time()))
        found: dict[str, Effect] = {}
        try:
            for identity in identities:
                for effect in (yield Do(tool.read_back, (identity,))):
                    found[effect.effect_id] = _effect(tool.definition, effect)
        except Exception:  # noqa: BLE001 - it cannot tell, so nobody knows
            continue
        try:
            known = _attribute(calls, name, found.values(), None)
            stored = None if known is None else [_stored(tool.definition, effect, names) for effect in known]
        except ContractError:  # a value that has to be compared cannot be stored
            continue
        if stored is not None:
            read_tools.append(name)
            effects += stored
    return EffectsRead(tuple(read_tools), tuple(effects), seen=seen_in(calls.events))


def read_since_the_last_call(events: Iterable[Event], tools: Iterable[str]) -> bool:
    """Somebody has tried to read these back after the last call to them, also one in another process.
    What that reading had to leave out stays unknown, and a second one would find no more."""
    calls = Calls(events)
    last = next((event for event in reversed(calls.root) if isinstance(event.body, EffectsRead)), None)
    return last is not None and not any(calls.called_after(name, last) for name in tools)


def attributed(
    events: Iterable[Event], tools: Iterable[str], effects: Iterable[Effect], seen: Mapping[str, int] | None,
    *, names: EffectNames,
) -> EffectsRead:
    """The same for effects that all happened during this run, such as those of a sandbox. `seen` is what was on
    record before somebody read them, and None if nobody noted it."""
    calls, read_tools, out = Calls(events), tuple(tools), []
    given = list(effects)
    for name in read_tools:
        known = _attribute(calls, name, [e for e in given if e.tool == name], frozenset()) or []
        tool = calls.tools.get(name)
        out += known if tool is None else [_stored(tool, effect, names) for effect in known]
    return EffectsRead(read_tools, tuple(out), seen=None if seen is None else dict(seen))


def drive(flow: Flow) -> Any:
    value, error = None, None
    while True:
        try:
            step = flow.send(value) if error is None else flow.throw(error)
        except StopIteration as done:
            return done.value
        value, error = None, None
        if isinstance(step, Sleep):
            time.sleep(step.seconds)
            continue
        assert isinstance(step, Do)
        try:
            value = step.function(*step.args)
            if inspect.iscoroutine(value):
                value.close()
                raise TypeError("this read_back is async: use aread_effects()")
        except Exception as exc:  # noqa: BLE001 - the flow decides
            error = exc


async def adrive(flow: Flow) -> Any:
    import asyncio

    value, error = None, None
    while True:
        try:
            step = flow.send(value) if error is None else flow.throw(error)
        except StopIteration as done:
            return done.value
        value, error = None, None
        if isinstance(step, Sleep):
            await asyncio.sleep(step.seconds)
            continue
        assert isinstance(step, Do)
        try:
            value = step.function(*step.args)
            if inspect.isawaitable(value):
                value = await value
        except Exception as exc:  # noqa: BLE001 - the flow decides
            error = exc


def _identities(calls: Calls, tool: ToolDef) -> list[dict[str, Any]] | None:
    """Everything that the run tried to act on or was asked to. None if a part is not on record."""
    found: dict[str, dict[str, Any]] = {}
    for call_id, call in calls.made.items():
        if call.tool == tool.name:
            action = calls.action(call_id)
            if action is None:
                return None
            found[action.key] = {name: call.arguments.value[name] for name in tool.identity_fields}
    for request in calls.context.requests or ():
        if request.tool == tool.name:
            try:
                action = ExternalAction.of(calls.context, tool, request.fields)
            except NoIdentity:
                continue
            found.setdefault(action.key, {name: request.fields[name] for name in tool.identity_fields})
    return list(found.values())


def _settled_at(calls: Calls, tool: ToolDef) -> int:
    """From then on, a write that cannot be found did not happen."""
    settle_ms = tool.read_back.settle_ms if tool.read_back else 0
    latest = 0
    for call_id, call in calls.made.items():
        if call.tool == tool.name:
            ended = calls.ended_ms(call_id)
            started = calls.started_ms(call_id) or 0
            latest = max(latest, ended or started + (tool.timeout_ms or 0))
    return latest + settle_ms


def _effect(tool: ToolDef, found: FoundEffect) -> Effect:
    fields = dict(found.fields)
    key = fields.pop(tool.key_argument, None) if tool.key_argument else None
    return Effect(
        found.effect_id, tool.name, None, key if isinstance(key, str) and key.strip() else None, fields
    )


def _stored(tool: ToolDef, effect: Effect, names: EffectNames, strict: bool = True) -> Effect:
    """For storage. Raises ContractError if an argument of the tool would go missing by accident: the
    referee compares it, and would take the gap for a field that the target system does not have."""
    fields = payload(effect.fields, tool.redact)
    if strict and fields.state not in (PayloadState.COMPLETE, PayloadState.REDACTED):
        hidden = {n for n, value in effect.fields.items() if n in tool.redact or is_secret(n, value)}
        compared = effect.fields.keys() & tool.input_schema.get("properties", {}).keys() - hidden
        for name in sorted(compared):
            if not fields.has(name):
                raise ContractError(f"{effect.id}.{name}", "cannot be stored exactly")
    key = None if tool.key_argument in tool.redact else effect.idempotency_key
    return replace(effect, id=names.stored_id(tool, effect.id), fields=fields.value or {}, idempotency_key=key)


def _attribute(
    calls: Calls, tool: str, effects: Iterable[Effect], before: frozenset[str] | None
) -> list[Effect] | None:
    """Name the call behind each effect, by the strongest evidence there is:

    1. the tool reported it to a call, also if a planned fault then hid it. The first such call made
    it, and a later one with the same key was answered with it; 2. it has the key that a call sent to
    the tool; 3. it is new since the write was claimed, and only one call can have made it. `before` holds effects that are older than the run.
    None means to take what was seen before the first write. None is returned if an effect may be
    older than the run, and that would matter.
    """
    mine = [call_id for call_id, call in calls.made.items() if call.tool == tool]
    reported: dict[str, str] = {}
    keys: dict[str, str] = {}
    for call_id in mine:
        key = calls.made[call_id].idempotency_key
        for effect_id in calls.told(call_id):
            reported.setdefault(effect_id, calls.maker(call_id))
        if key is not None and calls.maker(call_id) == call_id and not calls.did_not_run(call_id):
            keys.setdefault(key, call_id)
    definition = calls.tools.get(tool)
    out = []
    unclear: dict[str, ExternalAction] = {}
    extra = {effect_id for call_id in mine for effect_id in calls.extra.get(call_id, ())}
    for effect in effects:
        maker = effect.call_id or reported.get(effect.id) or keys.get(effect.idempotency_key or "")
        if not maker and effect.id not in reported:
            action = _action_of(calls, definition, effect)
            seen = (before, True) if before is not None else _seen_before(calls, mine, action)
            if seen is None:
                return None
            older, of_other_work = seen
            if effect.id in older and effect.id not in extra:
                if not of_other_work and action is not None:
                    unclear[action.key] = action
                continue
            likely = [c for c in mine if calls.may_have_written(c) and _same(calls.action(c), action)]
            maker = likely[0] if len(likely) == 1 else None
        out.append(replace(effect, call_id=maker if maker in calls.made else None))
    for key, action in unclear.items():
        # An earlier run of the same task may have made the old effect. That changes nothing if the
        # new ones alone are too many. Otherwise nobody knows how many this work has made.
        new = [e for e in out if (a := _action_of(calls, definition, e)) is not None and a.key == key]
        if len(new) <= action.allowed:
            return None
    return out


def _action_of(calls: Calls, tool: ToolDef | None, effect: Effect) -> ExternalAction | None:
    try:
        return None if tool is None else ExternalAction.of(calls.context, tool, effect.fields)
    except NoIdentity:
        return None


def _same(a: ExternalAction | None, b: ExternalAction | None) -> bool:
    return a is not None and b is not None and (a.key, a.content) == (b.key, b.content)


def _seen_before(
    calls: Calls, mine: list[str], action: ExternalAction | None
) -> tuple[frozenset[str], bool] | None:
    """The effects that were there before the first write of this action in the run, and whether they
    are known to be of other work. None if nobody looked."""
    if action is None:
        return None
    for call_id in mine:
        decision = calls.decisions.get(call_id)
        if decision is not None and decision.action_key == action.key:
            if decision.decision is Decision.RUN and decision.found_effect_ids is not None:
                # In the first slot nothing of this work came before. In a later one, some of these
                # effects belong to the writes of an earlier run.
                return frozenset(decision.found_effect_ids), decision.slot == 1
            break
    if action.tool in calls.before and action.key in calls.requested:
        return calls.before[action.tool], calls.context.task_id is None
    return None
