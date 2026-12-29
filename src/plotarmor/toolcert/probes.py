"""Makes the planned calls and records what they did. It judges nothing: `checks.py` does that, from the
events alone.

Each step is recorded like this. What does not apply, such as the calls of a last look, is left out:

    message (system)        what the step is for, and which records changed since the last look
    effects_before          what read_back lists for the thing that the step acts on
    tool_call, tool_result  one pair for each call
    effects_read            the same list afterwards
    message (system)        which records changed, and what was wrong with the answers
"""

from __future__ import annotations

import copy
import inspect
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.contract import Effect, canonical_json
from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import DEFAULT_PROJECT
from plotarmor.runtime.layers import is_unfinished
from plotarmor.runtime.payloads import payload
from plotarmor.runtime.tools import input_schema
from plotarmor.schema import (
    AgentVersion,
    ContractError,
    EffectsBefore,
    EffectsRead,
    Event,
    Message,
    Mode,
    Payload,
    PayloadState,
    Plane,
    Role,
    RunContext,
    RunEnded,
    RunOutcome,
    RunStarted,
    sha256_of,
)
from plotarmor.schema.action import normal
from plotarmor.schema.jsonschema import mismatches
from plotarmor.toolcert.plan import Plan, Planned, Probe, nowhere, same_json
from plotarmor.toolcert.recording import Answer, Caller, Clock, Log, retry_hint
from plotarmor.toolcert.setup import ToolTest

NOTE = "plotarmor.toolcert-events/v2"
MAX_PAGES = 50
MAX_ACCEPTED = 3  # so many bad calls that went through are proof enough, and each may have written
MAX_LATE_MS = 5_000  # nobody waits for the 30 seconds of a slow tool when all of its calls were fast
MAX_SHOWN = 20  # changed records in one note
Records = dict[str, Any]  # "collection/id" -> the record


@dataclass(frozen=True, slots=True)
class _StateValue:
    value: Any
    problem: str | None = None


class _Stop(Exception):
    """Going on would do harm or prove nothing. The message says why."""


@dataclass(frozen=True, slots=True)
class _Look:
    """What the test system holds. None: nobody can tell."""

    listed: list[FoundEffect] | None
    problem: str | None  # why read_back gave no list
    records: Records | None


def probe_request(facts: dict[str, Any], calls: Sequence[Payload]) -> dict[str, Any]:
    """Only the first page request is known before the tool returns a cursor."""
    return {**facts, "calls": [call.to_dict() for call in calls]}


def _number(
    identities: list[dict[str, Any]], identity: dict[str, Any] | None, probe: Probe | None = None
) -> int | None:
    if identity is None or probe is Probe.OTHER_IDENTITY:
        return None
    for index, known in enumerate(identities):
        if same_json(identity, known):
            return index
    identities.append(identity)
    return len(identities) - 1


class Probes:
    def __init__(self, test: ToolTest, plan: Plan) -> None:
        self._test, self._plan = test, plan
        self._tool, self._def = test.tool, test.tool.definition
        limit = self._def.timeout_ms
        self._patience_ms = 60_000 if limit is None else 2 * limit + 1_000
        self._other_identity: dict[str, Any] | None = None
        self._settings = self._opening()
        run_id = f"toolcert-{uuid.uuid4().hex}"
        agent = AgentVersion("toolcert", "1", config_sha256=sha256_of([self._def.digest(), self._settings]))
        context = RunContext("local", DEFAULT_PROJECT, run_id, agent, Plane.BUILD, Mode.OBSERVE, synthetic=True)
        self._clock = Clock(test.now_ms, test.wait_ms)
        self._log = Log(context, self._clock)
        self._caller = Caller(test.tool, self._log)
        self._messages = self._calls = 0
        self._made = 0  # effects so far, or calls that may have had one
        self._key_deadline: int | None = None
        self._sees = test.state is not None  # an effect would be seen. For read_back that has to be shown
        self._accepted = 0
        self._hung = False
        self._identities: list[dict[str, Any]] = []
        self._listed: dict[int, list[FoundEffect]] = {}  # the last list, by the number of the identity
        self._new: dict[str, FoundEffect] = {}
        self._records: Records | None = None

    def run(self) -> tuple[Event, ...]:
        try:
            start = self._records = self._state()
            again = self._state()
        except _Stop as stop:
            raise ValueError(f"{self._def.name}: {stop}") from stop
        if not _same_records(start, again):
            raise ValueError(
                f"{self._def.name}: `state` changes without any call. Leave out what changes by itself, "
                "such as a time, and let nobody else use the test system"
            )
        self._log.record(RunStarted(self._log.context, (self._def,)))
        self._note(self._settings)
        outcome, reason, todo = RunOutcome.COMPLETED, "", list(self._plan.steps)
        try:
            while todo:
                self._run_step(todo[0])
                todo.pop(0)
        except _Stop as stop:
            outcome, reason = RunOutcome.FAILED, str(stop)
            self._note({"left_out": sorted({step.probe for step in todo}), "why": reason})
        self._note(
            {
                "left_behind": self._left_behind(start),
                "effects": self._made,
                "events_before": len(self._log.events),
                "evidence_sha256": sha256_of([event.to_dict() for event in self._log.events]),
            }
        )
        self._log.record(RunEnded(outcome, self._log.lost, reason))
        self._log.close()
        self._caller.close()
        return tuple(self._log.events)

    def _opening(self) -> dict[str, Any]:
        test, plan = self._test, self._plan
        identities: list[dict[str, Any]] = []
        requests = []
        for step in plan.steps:
            if step.probe is Probe.LATE:
                continue
            if step.probe is Probe.OTHER_IDENTITY:
                self._other_identity = nowhere(identities[0]) if identities else None
                identity = self._other_identity
            else:
                identity = None if step.probe is Probe.PAGES else self._identity(step.calls[0])
            facts = {
                "probe": step.probe,
                "about": step.about,
                "identity": self._clean(identity),
                "identity_number": _number(identities, identity, step.probe),
                **step.facts,
            }
            requests.append(probe_request(facts, [payload(args, self._def.redact) for args in step.calls]))
        return {
            "format": NOTE,
            "environment": test.environment,
            "planned": {
                "calls": plan.calls,
                "effects": plan.effects,
                "max_effects": plan.max_effects,
                "probes": [step.probe for step in plan.steps],
                "requests_sha256": sha256_of(requests),
                "requests": requests,
                "key_lasts_ms": test.key_lasts_ms,
            },
            "example_given": not plan.generated,
            "policy": test.policy.to_dict() if test.policy else None,
            "patience_ms": self._patience_ms,
            "from_hints": self._from_hints(),
        }

    def _from_hints(self) -> bool:
        """The input schema says no more than the type hints of the function, so nobody declared one."""
        return same_json(self._def.input_schema, input_schema(self._tool.function))

    # --- Steps -----------------------------------------------------------------------------------

    def _run_step(self, step: Planned) -> None:
        if step.probe is Probe.LATE:
            self._look_later()
        elif step.probe is Probe.OTHER_IDENTITY:
            if self._tool.read_back is not None and self._other_identity is not None:
                self._begin(step, self._other_identity)
        elif step.probe is Probe.INVALID and self._accepted >= MAX_ACCEPTED:
            self._leave_out(step, f"{MAX_ACCEPTED} other bad calls had already gone through")
        elif self._made + len(step.calls) > self._plan.max_effects:
            self._leave_out(step, f"it could pass the limit of {self._plan.max_effects} effects")
        elif step.probe is Probe.PAGES:
            self._pages(step)
        else:
            went_through = self._make(step)
            if went_through and step.probe is Probe.INVALID and step.facts["field"] == self._def.key_argument:
                again = replace(step, probe=Probe.ODD_KEY, about=f"{step.about}, sent again")
                self._run_step(again)

    def _leave_out(self, step: Planned, why: str) -> None:
        self._note({"left_out": [step.probe], "about": step.about, "why": why})

    def _make(self, step: Planned) -> bool:
        """True if a call went through."""
        identity = self._identity(step.calls[0])
        deadline = self._key_deadline
        if deadline is not None and "wait_ms" in step.facts:
            self._clock.wait(deadline - self._clock.now_ms())
        self._begin(step, identity)
        if step.probe is Probe.FIRST and self._test.key_lasts_ms and self._def.key_argument:
            self._key_deadline = self._clock.now_ms() + self._test.key_lasts_ms
        answers = self._call(step, step.calls)
        fits = [_fits(step.function or self._tool.function, arguments) for arguments in step.calls]
        went_through = [a for a in answers.values() if a.ended and a.error is None]
        silent = self._end(identity, answers, ran=any(fits))
        if step.probe is Probe.INVALID and went_through:
            self._accepted += 1
        if step.probe is Probe.FIRST and went_through and silent and self._def.writes:
            # The tool said that it wrote, and nothing shows it. If the effect comes later, it would
            # be taken for one of the next calls.
            if self._look_later():
                raise _Stop("effects appear later than declared, so they cannot be counted")
        return bool(went_through)

    def _call(self, step: Planned, arguments: Sequence[dict[str, Any]]) -> dict[str, Answer]:
        calls = {}
        for item in arguments:
            self._calls += 1
            calls[f"call-{self._calls}"] = copy.deepcopy(item)
        return self._caller.call(calls, step.function or self._tool.function, self._patience_ms)

    def _pages(self, step: Planned) -> None:
        paging = self._def.pagination
        assert paging is not None
        listing = step.calls[0]
        facts: dict[str, Any] = {}
        if self._test.all_items is not None:
            try:
                facts["expected"] = payload(list(self._ask(self._test.all_items, listing)), self._def.redact).to_dict()
            except Exception as error:  # noqa: BLE001 - then nobody knows what the list should hold
                facts["expected_problem"] = _kind(error)
        self._begin(replace(step, facts=facts), None)
        answers: dict[str, Answer] = {}
        cursors: list[Any] = []
        while len(cursors) < MAX_PAGES:
            arguments = {**listing, **({paging.cursor_argument: cursors[-1]} if cursors else {})}
            page = self._call(step, [arguments])
            answers |= page
            result = next(iter(page.values())).result
            cursor = result.get(paging.next_cursor_field) if isinstance(result, dict) else None
            if cursor in (None, "") or any(same_json(cursor, earlier) for earlier in cursors):
                break
            cursors.append(cursor)
        self._end(None, answers)

    def _look_later(self) -> bool:
        """Wait until no call may still be writing, and look at everything again. True if something
        appeared since the last look."""
        wait_ms = self._def.timeout_ms or 0
        if self._test.wait_ms is None and self._test.slow is None and not self._hung:
            wait_ms = min(wait_ms, MAX_LATE_MS)  # every call has ended, so this is only for work left behind
        self._clock.wait(wait_ms)
        step = Planned(Probe.LATE, f"a last look, {wait_ms} ms after the last call")
        look_at: list[dict[str, Any] | None] = [*self._identities] or [None]
        return any([self._begin(step, identity) for identity in look_at])

    # --- What a step records -----------------------------------------------------------------------

    def _begin(self, step: Planned, identity: dict[str, Any] | None) -> bool:
        """Look, and record it. True if something appeared since the last look."""
        look = self._look(identity)
        number = _number(self._identities, identity, step.probe)
        known = self._listed.get(number) if number is not None else None
        changed = _changes(self._records, look.records)
        self._note(
            {
                "probe": step.probe,
                "about": step.about,
                "identity": self._clean(identity),
                "identity_number": number,
                "changed_before": self._shown(changed),
                "read_back_problem": look.problem,
                **step.facts,
            }
        )
        if look.listed is not None:
            self._log.record(EffectsBefore((self._def.name,), self._effects(look.listed)))
        appeared = look.listed is not None and known is not None and bool(new(known, look.listed))
        self._remember(number, look)
        return bool(changed) or appeared

    def _end(self, identity: dict[str, Any] | None, answers: Mapping[str, Answer], ran: bool = True) -> bool:
        """Look again after the calls. True if somebody looked and nothing changed. `ran` is False if
        Python refused the arguments before the first line of the tool."""
        accepted = sum(a.ended and a.error is None for a in answers.values())
        hung = sum(not a.ended for a in answers.values())
        if self._def.read_back is not None and (accepted or hung or self._records is None):
            self._clock.wait(self._def.read_back.settle_ms)
        number = _number(self._identities, identity)
        before = None if number is None else self._listed.get(number)
        look = self._look(identity)
        changed = _changes(self._records, look.records)
        fresh = None if before is None or look.listed is None else new(before, look.listed)
        if look.listed is not None:
            self._log.record(EffectsRead((self._def.name,), self._effects(look.listed)))
        self._note(
            {
                "observed": {
                    "ran": ran,
                    "changed": self._shown(changed),
                    "read_back_problem": look.problem,
                    "answers": [self._answer(call_id, a) for call_id, a in answers.items()],
                    "found": [self._found(effect) for effect in fresh or ()],
                }
            }
        )
        self._remember(number, look)
        for effect in fresh or ():
            self._new[canonical_json([effect.effect_id, self._clean(dict(effect.fields))])] = effect
        seen = fresh is not None or changed is not None
        self._sees = self._sees or bool(fresh)
        self._made += max(len(fresh or ()), bool(changed), 0 if self._sees and seen else accepted + hung)
        if hung:
            self._hung = True
            self._look_later()
            raise _Stop(f"a call had not ended after {self._patience_ms} ms, and may still write")
        return seen and not fresh and not changed

    def _answer(self, call_id: str, answer: Answer) -> dict[str, Any]:
        problems = self._problems(answer.result) if answer.ended and answer.error is None else []
        hint = retry_hint(answer.error)
        return {
            "call_id": call_id,
            "ended": answer.ended,
            "unfinished": is_unfinished(answer.result),
            "problems": problems,
            "retry": hint,
        }

    def _problems(self, result: Any) -> list[str]:
        """What breaks the output schema. It is worked out here, from the whole answer: the stored one
        can lack a redacted field."""
        schema = self._def.output_schema
        if schema is None:
            return []
        return [*mismatches(schema, result, "result"), *decimals(schema, result, "result", schema)][:5]

    def _found(self, effect: FoundEffect) -> dict[str, Any]:
        return {
            "effect_id": effect.effect_id,
            "result": None if effect.result is None else payload(effect.result, self._def.redact).to_dict(),
            "problems": [] if effect.result is None else self._problems(effect.result),
        }

    def _remember(self, number: int | None, look: _Look) -> None:
        self._records = look.records
        if number is not None and look.listed is not None:
            self._listed[number] = look.listed

    def _note(self, content: dict[str, Any]) -> None:
        self._messages += 1
        self._log.record(Message(f"note-{self._messages}", Role.SYSTEM, Payload.of(content)))

    # --- Looking at the test system -------------------------------------------------------------------

    def _identity(self, arguments: Mapping[str, Any]) -> dict[str, Any] | None:
        """None if the tool or the call does not say which thing it acts on."""
        try:
            identity = {name: normal(arguments.get(name)) for name in self._def.identity_fields}
        except ContractError:
            return None
        return identity if identity and None not in identity.values() else None

    def _look(self, identity: dict[str, Any] | None) -> _Look:
        records = self._state()
        if identity is None or self._tool.read_back is None:
            return _Look(None, None, records)
        try:
            listed = list(self._ask(self._tool.read_back, dict(identity)))
            self._effects(listed)
        except Exception as error:  # noqa: BLE001 - it cannot tell, which is an answer too
            return _Look(None, _kind(error), records)
        return _Look(listed, None, records)

    def _state(self) -> Records | None:
        if self._test.state is None:
            return None
        records: Records = {}
        try:
            for collection, items in self._ask(self._test.state).items():
                for item in items:
                    name = f"{collection}/{item['id']}"
                    while name in records:
                        name += " (again)"
                    stored = Payload.of(dict(item))
                    problem = None if stored.state is PayloadState.COMPLETE else _state_problem(name, stored)
                    records[name] = _StateValue(stored.value if problem is None else None, problem)
        except Exception as error:  # noqa: BLE001 - without it nothing can be counted
            self._records = None
            raise _Stop(f"`state` must return records with an `id` by collection, but: {_kind(error)}") from error
        return records

    def _ask(self, hook: Any, *args: Any) -> Any:
        return self._caller.ask(hook, *args)

    def _effects(self, found: list[FoundEffect]) -> tuple[Effect, ...]:
        return tuple(
            Effect(e.effect_id, self._def.name, None, None, self._clean(dict(e.fields)) or {}) for e in found
        )

    def _clean(self, value: Any) -> Any:
        return payload(value, self._def.redact).value

    def _shown(self, changed: dict[str, tuple[Any, Any]] | None) -> list[dict[str, Any]] | None:
        if changed is None:
            return None
        items = list(changed.items())[:MAX_SHOWN]
        out = []
        for name, (before, after) in items:
            problem = (before.problem if isinstance(before, _StateValue) else None) or (
                after.problem if isinstance(after, _StateValue) else None
            )
            if problem is not None:
                out.append({"record": name, "problem": problem})
            else:
                out.append({"record": name, "before": _state_value(before), "after": _state_value(after)})
        if Payload.of(out).state is PayloadState.TOO_LARGE:
            return [{"record": name, "problem": "state changes are too large to store"} for name, _ in items]
        return out

    def _left_behind(self, start: Records | None) -> list[str] | None:
        """None: nobody can tell."""
        if self._records is None and start is not None:
            return None
        changed = _changes(start, self._records)
        if changed is not None:
            words = {(True, False): "added", (False, True): "deleted", (False, False): "changed"}
            return [f"{name} ({words[b is None, a is None]})" for name, (b, a) in changed.items()]
        if self._listed:
            return [f"{effect.effect_id} (added)" for effect in self._new.values()]
        return None


def _state_value(value: Any) -> Any:
    return value.value if isinstance(value, _StateValue) else value


def _state_problem(name: str, stored: Payload) -> str:
    fields = ", ".join(stored.removed) if stored.removed else "the record"
    return f"{name} cannot be compared: {fields} is not stored whole"

def decimals(schema: Any, value: Any, where: str, root: Any) -> list[str]:
    """Where a value is a decimal, such as 100.0, and the schema says whole number."""
    if not isinstance(schema, dict):
        return []
    out: list[str] = []
    if "$ref" in schema:
        target = root.get("$defs", {}).get(str(schema["$ref"]).removeprefix("#/$defs/"))
        out += decimals(target, value, where, root)
    alternatives: list[str] = []
    for option in schema.get("anyOf", ()):
        rule = {"$defs": root.get("$defs", {}), **option} if isinstance(option, dict) else option
        if not mismatches(rule, value):
            alternatives = decimals(option, value, where, root)
            if not alternatives:
                break
    out += alternatives
    if isinstance(value, float) and value.is_integer():
        kinds = schema.get("type", ())
        if "integer" in kinds and "number" not in kinds:
            out.append(f"{where} is {value}, a decimal, and not a whole number")
    if isinstance(value, dict):
        for name, item in value.items():
            field = schema.get("properties", {}).get(name, schema.get("additionalProperties"))
            out += decimals(field, item, f"{where}.{name}", root)
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            out += decimals(schema.get("items"), item, f"{where}[{i}]", root)
    return out


def _fits(function: Any, arguments: Mapping[str, Any]) -> bool:
    """Whether Python would start the function with these arguments. A wrapper counts as it is: it may do
    something before it calls the function inside."""
    try:
        inspect.signature(function, follow_wrapped=False).bind(**arguments)
    except TypeError:
        return False
    except ValueError:  # a function without a signature
        return True
    return True


def new(before: Sequence[Any], after: Sequence[Any]) -> list[Any]:
    """The effects in `after` that are not in `before`. Two effects can have the same id."""
    seen = Counter(_mark(effect) for effect in before)
    out = []
    for effect in after:
        if seen[_mark(effect)] > 0:
            seen[_mark(effect)] -= 1
        else:
            out.append(effect)
    return out


def _mark(effect: Any) -> str:
    name = effect.effect_id if isinstance(effect, FoundEffect) else effect.id
    return canonical_json([name, Payload.of(dict(effect.fields)).value])


def _changes(before: Records | None, after: Records | None) -> dict[str, tuple[Any, Any]] | None:
    if before is None or after is None:
        return None
    return {
        name: (before.get(name), after.get(name))
        for name in dict.fromkeys((*before, *after))
        if not _same_state(before.get(name), after.get(name))
    }


def _same_records(before: Records | None, after: Records | None) -> bool:
    if before is None or after is None:
        return before is after
    if before.keys() != after.keys():
        return False
    for name in before:
        left, right = before[name], after[name]
        if isinstance(left, _StateValue) and isinstance(right, _StateValue) and left.problem and right.problem:
            continue
        if not _same_state(left, right):
            return False
    return True


def _same_state(before: Any, after: Any) -> bool:
    if before is None or after is None:
        return before is after
    if not isinstance(before, _StateValue) or not isinstance(after, _StateValue):
        return same_json(_state_value(before), _state_value(after))
    return before.problem is None and after.problem is None and same_json(before.value, after.value)


def _kind(error: Exception) -> str:
    """What went wrong, without the text: it may hold data."""
    return type(error).__name__
