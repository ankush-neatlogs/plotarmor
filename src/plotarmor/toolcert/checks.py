"""Decides the checks of a tool from the events of its test. The same events always give the same checks.

Each check looks at some calls and collects parts. The worst part decides, in the order of `combine`,
and its text and evidence are what the reader sees.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from plotarmor.contract import ContractError, Effect, Status, canonical_json
from plotarmor.schema import (
    Check,
    EffectsBefore,
    EffectsRead,
    ErrorMeaning,
    Event,
    EvidenceRef,
    ExternalAction,
    Idempotency,
    Message,
    NoIdentity,
    Payload,
    PayloadState,
    RecordType,
    ResultStatus,
    Role,
    RunContext,
    RunEnded,
    RunStarted,
    SideEffectKind,
    ToolCall,
    ToolDef,
    ToolResult,
    combine,
)
from plotarmor.schema.jsonschema import unsupported
from plotarmor.toolcert.plan import Probe
from plotarmor.toolcert.probes import NOTE, new
from plotarmor.toolcert.setup import AUTH_CASES, NO_PERMISSION, Policy

MET, NOT_MET = Status.MET, Status.NOT_MET
OPEN, CONFLICT = Status.NOT_ASSESSED, Status.INCONCLUSIVE
MAX_TEXTS = 3
Evidence = tuple[EvidenceRef, ...]


@dataclass(frozen=True, slots=True)
class Part:
    """`missing` completes "Missing: ..." for a part that could not be assessed."""

    status: Status
    text: str = ""
    evidence: Evidence = ()
    missing: str = ""


# --- Reading the events ------------------------------------------------------------------------------


@dataclass(slots=True)
class Call:
    started: Event
    ended: Event | None = None
    hung: bool = False
    problems: tuple[str, ...] = ()
    retry: Any = None

    @property
    def made(self) -> ToolCall:
        assert isinstance(self.started.body, ToolCall)
        return self.started.body

    @property
    def result(self) -> ToolResult | None:
        return self.ended.body if self.ended is not None and isinstance(self.ended.body, ToolResult) else None

    @property
    def status(self) -> ResultStatus | None:
        """None: it hangs, or it returned something that does its work later, such as a generator."""
        return self.result.status if self.result else None

    @property
    def ok(self) -> bool:
        return self.status is ResultStatus.OK

    @property
    def code(self) -> str:
        return self.result.error.code if self.result and self.result.error else ""


@dataclass(slots=True)
class Step:
    note: Event
    facts: dict[str, Any]
    calls: list[Call] = field(default_factory=list)
    before: Event | None = None
    after: Event | None = None
    seen_note: Event | None = None
    seen: dict[str, Any] = field(default_factory=dict)

    @property
    def probe(self) -> str:
        return str(self.facts["probe"])

    @property
    def about(self) -> str:
        return str(self.facts["about"])

    @property
    def new(self) -> list[Effect] | None:
        """The effects that read_back lists after the calls and not before. None: it was not asked."""
        if self.before is None or self.after is None:
            return None
        return new(listed(self.before), listed(self.after))

    @property
    def changed(self) -> list[dict[str, Any]] | None:
        return self.seen.get("changed")

    @property
    def wrote(self) -> bool | None:
        """None: nobody looked."""
        if self.new or self.changed:
            return True
        return None if self.new is None and self.changed is None else False


def listed(event: Event | None) -> tuple[Effect, ...]:
    return event.body.effects if event and isinstance(event.body, (EffectsBefore, EffectsRead)) else ()


class Facts:
    """The events of one test, by step."""

    def __init__(self, events: Sequence[Event]) -> None:
        self.events = tuple(events)
        body = self.events[0].body if self.events else None
        if not isinstance(body, RunStarted) or len(body.tools) != 1:
            raise ContractError("events", "are not those of a ToolCert test")
        self.context: RunContext = body.context
        self.tool: ToolDef = body.tools[0]
        self.opening: dict[str, Any] = {}
        self.steps: list[Step] = []
        self.left_out: list[tuple[Event, dict[str, Any]]] = []
        self.left_behind: list[str] | None = None
        self.effects = 0
        self.lost: Event | None = None  # the end of a test in which something could not be recorded
        self._cache: dict[int, dict[str, Any]] = {}
        calls: dict[str, Call] = {}
        for event in self.events[1:]:
            body = event.body
            step = self.steps[-1] if self.steps else None
            if isinstance(body, Message) and body.role is Role.SYSTEM and isinstance(body.content.value, dict):
                self._note(event, body.content.value)
            elif isinstance(body, ToolCall) and step is not None:
                calls[body.call_id] = Call(event)
                step.calls.append(calls[body.call_id])
            elif isinstance(body, ToolResult) and body.call_id in calls:
                calls[body.call_id].ended = event
            elif isinstance(body, EffectsBefore) and step is not None:
                step.before = event
            elif isinstance(body, EffectsRead) and step is not None:
                step.after = event
            elif isinstance(body, RunEnded):
                self.lost = event if body.lost_events else None
        if self.opening.get("format") != NOTE:
            raise ContractError("events", "are not those of a ToolCert test")

    def _note(self, event: Event, note: dict[str, Any]) -> None:
        if "format" in note:
            self.opening = note
        elif "probe" in note:
            self.steps.append(Step(event, note))
        elif "observed" in note and self.steps:
            step = self.steps[-1]
            step.seen_note, step.seen = event, note["observed"]
            for answer in step.seen["answers"]:
                for call in step.calls:
                    if call.made.call_id == answer["call_id"]:
                        call.hung, call.retry = not answer["ended"], answer["retry"]
                        call.problems = tuple(answer["problems"])
        elif "left_out" in note:
            self.left_out.append((event, note))
        elif "left_behind" in note:
            self.left_behind, self.effects = note["left_behind"], note["effects"]

    def of(self, *probes: Probe) -> list[Step]:
        return [step for step in self.steps if step.probe in probes]

    def one(self, probe: Probe) -> Step | None:
        """The step of this kind, if its calls were made."""
        return next((step for step in self.of(probe) if step.calls), None)

    @property
    def works(self) -> bool:
        """The example call went through. Without that, a refusal of another call shows nothing."""
        first = self.one(Probe.FIRST)
        return first is not None and first.calls[0].ok

    # Evidence

    def cite(self, event: Event | None, path: str = "body") -> Evidence:
        if event is None:
            return ()
        record = self._cache.setdefault(event.seq, event.to_dict())
        return (EvidenceRef.to(self.context.run_id, RecordType.EVENT, str(event.seq), record, path),)

    def defined(self, path: str) -> Evidence:
        definition = self.tool.to_dict()
        return (EvidenceRef.to(None, RecordType.TOOL_DEFINITION, self.tool.digest(), definition, path),)

    def call(self, *calls: Call) -> Evidence:
        """What was sent and what came back."""
        out: Evidence = ()
        for call in calls:
            out += self.cite(call.started, "body.arguments") + self.cite(call.ended)
        return out

    def seen(self, step: Step) -> Evidence:
        """What the test system held before and after."""
        out = self.cite(step.before, "body.effects") + self.cite(step.after, "body.effects")
        if step.changed is not None:
            out += self.cite(step.seen_note, "body.content.value.observed.changed")
        return out


# --- The checks ------------------------------------------------------------------------------------------


def assess(events: Sequence[Event]) -> tuple[Check, ...]:
    """Every check of a tool, from the recorded events of its test. Raises ContractError if they are
    not the events of such a test."""
    facts = Facts(events)
    return tuple(_check(facts, name, decide) for name, decide in CHECKS.items())


def _check(facts: Facts, name: str, decide: Callable[[Facts], Iterable[Part]]) -> Check:
    tool = facts.tool
    full = f"toolcert.{name}"
    parts = [*decide(facts), *_left_out(facts, name)]
    status = combine(part.status for part in parts)
    reason = _does_not_apply(facts, name)
    # What the test showed counts for more than what the definition says.
    if status is OPEN and reason is not None:
        return Check(full, tool.name, Status.NOT_APPLICABLE, reason[0], reason[1])
    worst = [part for part in parts if part.status is status]
    texts = list(dict.fromkeys(part.text for part in worst if part.text))
    more = [f"And {len(texts) - MAX_TEXTS} more like this."] if len(texts) > MAX_TEXTS else []
    evidence = dict.fromkeys(ref for part in worst for ref in part.evidence)
    missing = dict.fromkeys(part.missing for part in worst if part.missing)
    measured, limit = _measured(facts) if name == "timeout" else (None, None)
    summary = " ".join(texts[:MAX_TEXTS] + more)
    return Check(full, tool.name, status, summary, tuple(evidence), tuple(missing), measured, limit)


def _does_not_apply(facts: Facts, name: str) -> tuple[str, Evidence] | None:
    if name in facts.tool.not_applicable:
        return facts.tool.not_applicable[name], facts.defined(f"not_applicable.{name}")
    if name in ("idempotency", "read_back") and not facts.tool.writes:
        return f"{facts.tool.name} is declared as a read.", facts.defined("side_effect")
    return None


_USES = {
    "schema": (Probe.INVALID, Probe.FIRST, Probe.MINIMAL, Probe.EXAMPLE),
    "output": (Probe.FIRST,),
    "errors": (Probe.FAILURE, Probe.FIRST),
    "timeout": (Probe.FIRST, Probe.SLOW, Probe.LATE),
    "idempotency": (Probe.FIRST, Probe.REPEAT, Probe.OTHER_CONTENT, Probe.OTHER_KEY, Probe.PARALLEL),
    "read_back": (Probe.FIRST, Probe.OTHER_IDENTITY, Probe.REPEAT, Probe.OTHER_CONTENT, Probe.OTHER_KEY),
    "side_effect": (Probe.FIRST,),
    "auth": (Probe.AUTH,),
    "pagination": (Probe.PAGES, Probe.CURSOR),
    "rate_limits": (Probe.RATE_LIMITED,),
}


def _left_out(facts: Facts, name: str) -> Iterator[Part]:
    if facts.lost is not None:
        text = "Some events could not be recorded."
        yield Part(OPEN, text, facts.cite(facts.lost, "body.lost_events"), "a complete record")
    for event, note in facts.left_out:
        if set(note["left_out"]) & set(_USES.get(name, ())):
            what = note.get("about") or "A part of the test"
            text = f"{_upper(what)} was left out: {note['why']}."
            yield Part(OPEN, text, facts.cite(event), f"{what}, which was left out")


def _schema(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    unknown = unsupported(tool.input_schema)
    if unknown:
        text = f"ToolCert cannot decide {', '.join(unknown)} in the input schema."
        yield Part(OPEN, text, facts.defined("input_schema"), f"an input schema without {', '.join(unknown)}")
    first = facts.one(Probe.FIRST)
    if first is not None and not first.calls[0].ok:
        yield _example_fails(facts, first.calls[0])
    for step in facts.of(Probe.MINIMAL, Probe.EXAMPLE, Probe.PARALLEL):
        failed = [c for c in step.calls if c.status is ResultStatus.ERROR and c.code not in tool.errors]
        if failed and not any(call.ok for call in step.calls):
            text = f"The schema allows {step.about}, but {tool.name} failed with {failed[0].code}."
            yield Part(NOT_MET, text, facts.call(failed[0]) + facts.defined("input_schema"))
        elif step.probe == Probe.EXAMPLE and not step.calls[0].ok and step.calls[0].status is not None:
            text = f"{_upper(step.about)} should work, but failed with {step.calls[0].code}."
            yield Part(NOT_MET, text, facts.call(step.calls[0]))
    invalid = facts.of(Probe.INVALID)
    if not invalid:
        text = "The input schema allows everything, so there is no wrong call to try."
        yield Part(OPEN, text, facts.defined("input_schema"), "an input schema that says what the tool takes")
    for step in invalid:
        yield _refusal(facts, step, step.calls[0], f"{tool.name} accepted {step.about}")
    if facts.works:
        good = [call for step in facts.steps for call in step.calls if _valid(step) and call.ok]
        text = (
            f"{_count(len(good), 'valid call')} worked, and {_count(len(invalid), 'wrong call')} "
            f"{'was' if len(invalid) == 1 else 'were'} refused without an effect."
        )
        yield Part(MET, text, facts.call(good[0]))


def _example_fails(facts: Facts, call: Call) -> Part:
    how = "did not end" if call.status is None else f"failed with {call.code}"
    if facts.opening["example_given"]:
        return Part(NOT_MET, f"The example call should work, but it {how}.", facts.call(call))
    text = f"No example was given, and the call that ToolCert made up {how}."
    return Part(OPEN, text, facts.call(call), "an example of a call that works")


def _valid(step: Step) -> bool:
    """The calls of the step fit the input schema, or their owner says that they work."""
    return step.probe not in (Probe.INVALID, Probe.FAILURE, Probe.AUTH, Probe.CURSOR, Probe.RATE_LIMITED)


def _refusal(facts: Facts, step: Step, call: Call, accepted: str) -> Part:
    """The call must fail, not hang or time out, and must not write."""
    evidence = facts.call(call) + facts.seen(step)
    if call.ok:
        wrote = ", and it had an effect" if step.wrote else ""
        return Part(NOT_MET, f"{accepted}{wrote}.", evidence)
    if step.wrote:
        return Part(NOT_MET, f"{facts.tool.name} refused {step.about}, but wrote all the same.", evidence)
    if call.status is not ResultStatus.ERROR:
        text = f"{facts.tool.name} gave no answer to {step.about}, so nobody knows if it was refused."
        return Part(OPEN, text, evidence, f"an answer to {step.about}")
    if step.wrote is None and facts.tool.writes:
        text = f"{facts.tool.name} refused {step.about}, but nobody can see whether it wrote something."
        return Part(OPEN, text, evidence, "`state`, which shows what the test system holds")
    return Part(MET, "", evidence)


def _output(facts: Facts) -> Iterator[Part]:
    schema = facts.tool.output_schema
    if schema is None:
        text = f"{facts.tool.name} does not say what it returns."
        yield Part(OPEN, text, facts.defined("output_schema"), "an output schema")
        return
    unknown = unsupported(schema)
    if unknown:
        text = f"ToolCert cannot decide {', '.join(unknown)} in the output schema."
        yield Part(OPEN, text, facts.defined("output_schema"), f"an output schema without {', '.join(unknown)}")
    good = [(step, call) for step in facts.steps if _valid(step) for call in step.calls if call.ok]
    if not good:
        yield Part(OPEN, "No call worked.", (), "a call that works")
    for step, call in good:
        if call.problems:
            text = f"An answer breaks the output schema: {'; '.join(call.problems)}."
            where = facts.cite(step.seen_note, "body.content.value.observed.answers")
            yield Part(NOT_MET, text, facts.cite(call.ended, "body.result") + where)
        else:
            text = f"All {_count(len(good), 'answer')} had the declared form."
            yield Part(MET, text, facts.cite(call.ended, "body.result"))


def _errors(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    seen: set[str] = set()
    some = False
    for step in facts.steps:
        for call in step.calls:
            if call.ok and step.probe == Probe.FAILURE:
                text = f"{tool.name} reported success for {step.about}."
                yield Part(NOT_MET, text, facts.call(call) + facts.seen(step))
            if call.status is not ResultStatus.ERROR:
                continue
            some = True
            yield from _error(facts, step, call)
            if step.wrote is not None or not tool.writes:
                seen.add(call.code)
    yield from _false_success(facts)
    promised = [code for code, meaning in tool.errors.items() if meaning is ErrorMeaning.NO_EFFECT]
    open_codes = [code for code in promised if code not in seen]
    if tool.writes and open_codes:
        names = ", ".join(open_codes)
        text = f"Nothing shows that {names} really {'has' if len(open_codes) == 1 else 'have'} no effect."
        where = facts.defined("errors")
        yield Part(OPEN, text, where, f"`failures` with a call that ends with {names}, and a way to see effects")
    elif not some:
        yield Part(OPEN, "No call failed.", (), "`failures`: a call that must fail, and its error code")


def _error(facts: Facts, step: Step, call: Call) -> Iterator[Part]:
    tool, evidence = facts.tool, facts.call(call) + facts.seen(step)
    if not call.code.strip():
        yield Part(NOT_MET, f"{_upper(step.about)} failed without an error code.", evidence)
        return
    expected = step.facts.get("code") if step.probe == Probe.FAILURE else None
    if expected is not None and call.code != expected:
        text = f"{_upper(step.about)} failed with {call.code} instead."
        yield Part(NOT_MET, text, evidence)
    elif call.code not in tool.errors and step.probe != Probe.INVALID:
        text = f"{_upper(step.about)} failed with {call.code}, which the definition does not list."
        yield Part(NOT_MET, text, evidence + facts.defined("errors"))
    elif tool.errors.get(call.code) is ErrorMeaning.NO_EFFECT and step.wrote and not any(c.ok for c in step.calls):
        text = f"{call.code} is declared to have no effect, but {step.about} wrote something and failed with it."
        yield Part(NOT_MET, text, evidence + facts.defined(f"errors.{call.code}" if "." not in call.code else "errors"))
    else:
        yield Part(MET, "Good calls failed only with declared codes, and no code that is declared to have no effect had one.", evidence)


def _false_success(facts: Facts) -> Iterator[Part]:
    """A write that says it worked and wrote nothing."""
    tool, first = facts.tool, facts.one(Probe.FIRST)
    if not tool.writes or first is None or not first.calls[0].ok or first.wrote is not False or _late(facts):
        return
    evidence = facts.call(first.calls[0]) + facts.seen(first)
    if tool.idempotency is Idempotency.NATURAL:
        text = "The example call changed nothing. It may ask for what is already there."
        yield Part(OPEN, text, evidence, "an example that changes something")
    elif first.changed is not None:
        yield Part(NOT_MET, f"{tool.name} reported success, but nothing was written.", evidence)
    else:
        text = f"{tool.name} reported success, but read_back lists no effect. One of the two is wrong."
        yield Part(CONFLICT, text, evidence)


def _late(facts: Facts) -> list[tuple[Step, Evidence, bool]]:
    """Effects that appeared after the look that should have shown them: the step in which they were
    noticed, the evidence, and whether the test system itself changed late."""
    out: list[tuple[Step, Evidence, bool]] = []
    last: dict[int, Event] = {}
    for step in facts.steps:
        number = step.facts["identity_number"]
        if step.facts["changed_before"]:
            out.append((step, facts.cite(step.note, "body.content.value.changed_before"), True))
        elif number in last and step.before and new(listed(last[number]), listed(step.before)):
            evidence = facts.cite(last[number], "body.effects") + facts.cite(step.before, "body.effects")
            out.append((step, evidence, False))
        if number is not None and (step.after or step.before):
            last[number] = step.after or step.before  # type: ignore[assignment]
    # If the test system changed late, that explains why read_back lists something late.
    return [item for item in out if item[2]] or out


def _measured(facts: Facts) -> tuple[Any, Any]:
    calls = [call for step in facts.steps for call in step.calls]
    times = [call.result.duration_ms or 0 for call in calls if call.result]
    if any(call.hung for call in calls):
        times.append(facts.opening["patience_ms"])  # at least so long
    return (max(times) if times else None), facts.tool.timeout_ms


def _timeout(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    calls = [(step, call) for step in facts.steps for call in step.calls]
    limit = tool.timeout_ms
    if limit is None:
        yield Part(OPEN, f"{tool.name} declares no timeout_ms.", facts.defined("timeout_ms"), "timeout_ms")
        return
    for step, call in calls:
        took = call.result.duration_ms if call.result else None
        if call.hung:
            text = f"{_upper(step.about)} had not ended after {facts.opening['patience_ms']} ms. It declares {limit} ms."
            evidence = facts.cite(call.started) + facts.cite(step.seen_note, "body.content.value.observed.answers")
            yield Part(NOT_MET, text, evidence + facts.defined("timeout_ms"))
        elif call.status is None:
            text = f"{_upper(step.about)} returned something that does its work later, so nobody knows when it ends."
            yield Part(NOT_MET, text, facts.cite(call.started))
        elif took is not None and took > limit:
            text = f"{_upper(step.about)} took {took} ms. It declares {limit} ms."
            yield Part(NOT_MET, text, facts.cite(call.ended, "body.duration_ms") + facts.defined("timeout_ms"))
    for _, evidence, for_sure in _late(facts):
        if for_sure:
            text = f"{tool.name} was still writing after its call had ended and settle_ms had passed."
            yield Part(NOT_MET, text, evidence)
        else:
            text = "An effect appeared later than settle_ms after its call. The tool wrote late, or settle_ms is too short."
            yield Part(CONFLICT, text, evidence)
    if calls:
        slowest = max(calls, key=lambda pair: (pair[1].result.duration_ms or 0) if pair[1].result else 0)[1]
        slow = facts.one(Probe.SLOW)
        most = _measured(facts)[0]
        took_most = f"{most} ms" if most else "less than 1 ms"
        text = f"The slowest of {_count(len(calls), 'call')} took {took_most}. It declares {limit} ms."
        if tool.writes:
            text += " Nothing was written later."
        text += " This includes a slow system." if slow else " The system was never slow: no `slow` hook was given."
        last = facts.of(Probe.LATE)
        evidence = facts.cite(slowest.ended, "body.duration_ms") + facts.defined("timeout_ms")
        yield Part(MET, text, evidence + (facts.cite(last[-1].note) if last else ()))


def _idempotency(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    if not tool.writes:
        return
    first, repeat = facts.one(Probe.FIRST), facts.one(Probe.REPEAT)
    counted = facts.of(Probe.FIRST, Probe.REPEAT, Probe.OTHER_CONTENT, Probe.OTHER_KEY, Probe.PARALLEL)
    if counted and any(step.note.seq <= counted[-1].note.seq for step, _, _ in _late(facts)):
        yield Part(OPEN, "Effects appeared late, so they cannot be counted.", (), "effects that are visible in time")
        return
    if first is None or not first.calls[0].ok:
        yield Part(OPEN, "The example call did not work.", (), "an example of a call that works")
        return
    if not first.wrote:
        missing = "an example that changes something" if first.wrote is False else "a `read_back` or `state`"
        yield Part(OPEN, "No effect of the example call was seen, so none can be counted.", facts.seen(first), missing)
        return
    if len(first.new or ()) > 1:
        text = f"One call had {len(first.new or ())} effects."
        yield Part(NOT_MET, text, facts.call(first.calls[0]) + facts.seen(first))
    if repeat is None:
        return
    again = repeat.wrote
    evidence = facts.call(first.calls[0], repeat.calls[0]) + facts.seen(repeat)
    declared = facts.defined("idempotency")
    if repeat.changed and repeat.new is not None and not repeat.new:
        text = "The second call changed records, but read_back lists no second effect. One of the two is wrong."
        yield Part(CONFLICT, text, evidence)
    elif tool.idempotency is Idempotency.UNKNOWN:
        code = repeat.calls[0].code
        if again:
            found = 'had a second effect, which fits "none"'
        elif code:
            found = f'had no second effect, but failed with {code}. Declare "none", and the Shield answers a repeat'
        else:
            found = 'had no second effect, which fits "key" or "natural"'
        text = f"{tool.name} does not declare its idempotency. The same call again {found}."
        yield Part(OPEN, text, evidence + declared, "idempotency in the definition")
    elif tool.idempotency is Idempotency.NONE:
        yield from _repeats(facts, repeat, evidence + declared)
    elif again:
        how = "with the same key " if tool.idempotency is Idempotency.KEY else ""
        text = f"The same call {how}had a second effect. It declares {tool.idempotency.value!r}."
        yield Part(NOT_MET, text, evidence + declared)
    else:
        yield Part(MET, _promise(tool, repeat.calls[0]), evidence + declared)
        yield from _other_repeats(facts)


def _promise(tool: ToolDef, repeat: Call) -> str:
    if tool.idempotency is Idempotency.KEY:
        return "The same key never had a second effect: not again, not with other content, and not twice at once."
    text = "The same call never had a second effect: not again, and not twice at once."
    if repeat.code:
        # The Shield lets every call of such a tool through, so nobody else gives a better answer.
        text += f" But the repeat fails with {repeat.code}, also when only the first answer was lost."
    return text


def _repeats(facts: Facts, repeat: Step, evidence: Evidence) -> Iterator[Part]:
    """A tool that declares "none": a repeat does write again, and the Shield has to stop it."""
    tool, loose = facts.tool, repeat.facts.get("loose_key")
    if not repeat.wrote:
        text = "The same call again had no second effect. The tool is safer than it declares."
        yield Part(MET, text, evidence)
    elif loose is not None and repeat.calls[0].made.arguments.has(loose):
        text = f"{tool.name} takes {loose} and ignores it: the same key had a second effect."
        yield Part(NOT_MET, text, evidence)
    elif not tool.identity_fields:
        text = "A repeat has a second effect, and without identity_fields the Shield cannot recognize it."
        yield Part(NOT_MET, text, evidence)
    else:
        yield Part(MET, "A repeat has a second effect, as declared. The Shield has to stop it.", evidence)


def _other_repeats(facts: Facts) -> Iterator[Part]:
    keyed = facts.tool.idempotency is Idempotency.KEY
    content, twice = facts.one(Probe.OTHER_CONTENT), facts.one(Probe.PARALLEL)
    if keyed and content is not None:
        evidence = facts.call(content.calls[0]) + facts.seen(content)
        if content.wrote:
            yield Part(NOT_MET, "The same key with other content had a second effect.", evidence)
        else:
            yield Part(MET, "", evidence)
    if twice is None:
        return
    evidence = facts.call(*twice.calls) + facts.seen(twice)
    if twice.new is None:
        text = "Two calls at once were made, but without read_back their effects cannot be counted."
        yield Part(OPEN, text, evidence, "`read_back`, to count the effects of two calls at once")
    elif len(twice.new) > 1:
        text = f"The same call twice at once had {len(twice.new)} effects."
        yield Part(NOT_MET, text, evidence)
    elif not twice.new:
        text = "Two calls at once had no effect, so they show nothing."
        yield Part(OPEN, text, evidence, "a second example, about another thing, that works")
    else:
        yield Part(MET, "", evidence)


def _read_back(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    if not tool.writes:
        return
    if tool.read_back is None:
        text = f"{tool.name} has no read_back, so after a timeout nobody can tell whether it wrote."
        yield Part(OPEN, text, facts.defined("read_back"), "`read_back`: a function that lists the effects")
        return
    for _, evidence, for_sure in _late(facts):
        if not for_sure:
            ms = tool.read_back.settle_ms
            yield Part(NOT_MET, f"read_back listed an effect only later than settle_ms ({ms} ms) after its call.", evidence)
    found_any = False
    for step in facts.steps:
        problem = step.seen.get("read_back_problem") or step.facts["read_back_problem"]
        if step.probe == Probe.OTHER_IDENTITY:
            yield from _elsewhere(facts, step)
        elif problem and step.probe not in (Probe.INVALID, Probe.FAILURE):
            text = f"read_back failed with {problem}."
            yield Part(OPEN, text, facts.cite(step.seen_note or step.note), "a list of effects from read_back")
        if step.after is None or not _valid(step):
            continue
        yield from _listing(facts, step)
        for effect in step.new or ():
            found_any = True
            yield _effect(facts, step, effect)
        yield from _replays(facts, step)
    if not found_any:
        yield Part(OPEN, "No call had an effect that read_back could list.", (), "an example that changes something")


def _elsewhere(facts: Facts, step: Step) -> Iterator[Part]:
    if listed(step.before):
        text = "read_back lists effects for something that does not exist, so it ignores what it is asked for."
        yield Part(NOT_MET, text, facts.cite(step.note, "body.content.value.identity") + facts.cite(step.before, "body.effects"))


def _listing(facts: Facts, step: Step) -> Iterator[Part]:
    """The list as a whole: it has every effect that the calls reported, and tells them apart."""
    tool, effects = facts.tool, listed(step.after)
    after = facts.cite(step.after, "body.effects")
    ids = [effect.id for effect in effects]
    twice = next((i for i in ids if ids.count(i) > 1), None)
    if twice is not None:
        text = f"read_back lists two effects with the id {twice!r}, so they cannot be told apart."
        yield Part(NOT_MET, text, after)
    if step.changed and not step.new and step.probe in (Probe.FIRST, Probe.OTHER_KEY, Probe.EXAMPLE):
        text = f"{_upper(step.about)} changed records, but read_back does not list the effect."
        yield Part(NOT_MET, text, facts.call(step.calls[0]) + facts.seen(step))
    if tool.effect_id_field is None or tool.effect_id_field in tool.redact:
        return
    for call in step.calls:
        if not call.ok or call.result is None:
            continue
        reported = call.result.effect_id
        if reported is None:
            text = f"An answer has no {tool.effect_id_field}, which effect_id_field names."
            yield Part(NOT_MET, text, facts.cite(call.ended, "body.result") + facts.defined("effect_id_field"))
        elif reported not in ids and step.wrote:
            text = f"{tool.name} reported {reported!r}, but read_back does not list it."
            yield Part(NOT_MET, text, facts.cite(call.ended, "body.effect_id") + after)


def _effect(facts: Facts, step: Step, effect: Effect) -> Part:
    """The Shield compares the effect with the call. If they differ, it cannot recognize its own write."""
    tool, made = facts.tool, step.calls[0].made
    evidence = facts.cite(step.calls[0].started, "body.arguments") + facts.cite(step.after, "body.effects")
    named = (*tool.identity_fields, *tool.content_fields)
    hidden = [name for name in named if not made.arguments.has(name)]
    if hidden:
        text = f"{', '.join(hidden)} is not stored, so the effect cannot be compared with the call."
        return Part(OPEN, text, evidence, f"{', '.join(hidden)} in the record")
    try:
        sent = ExternalAction.of(facts.context, tool, made.arguments.value)
        found = ExternalAction.of(facts.context, tool, effect.fields)
    except NoIdentity as error:
        return Part(NOT_MET, f"read_back lists an effect that does not say what it is about: {error}.", evidence)
    for name in named:
        ours, theirs = ({**action.identity, **action.content}[name] for action in (sent, found))
        # What the call left out, the tool may choose. For the Shield it must be there all the same.
        if ours is not None and canonical_json(ours) != canonical_json(theirs):
            text = f"read_back lists an effect with {name} {_show(theirs)}, but the call had {_show(ours)}."
            return Part(NOT_MET, text, evidence)
        if name not in effect.fields and tool.idempotency is not Idempotency.NATURAL:
            text = f"read_back lists an effect without {name}, so the Shield cannot recognize it."
            return Part(NOT_MET, text, evidence)
    text = "read_back lists each effect once, with the values of its call and the answer for a repeat."
    return Part(MET, text, evidence)


def _replays(facts: Facts, step: Step) -> Iterator[Part]:
    """The Shield answers a repeat with the `result` that read_back gives."""
    tool = facts.tool
    where = facts.cite(step.seen_note, "body.content.value.observed.found")
    for item in step.seen.get("found", ()):
        if item["result"] is None:
            text = "read_back gives no `result`, so after a lost answer the Shield can only refuse a repeat."
            yield Part(OPEN, text, where, "the `result` of an effect in read_back")
            continue
        if item["problems"]:
            text = f"The `result` in read_back breaks the output schema: {'; '.join(item['problems'])}."
            yield Part(NOT_MET, text, where)
            continue
        good = [call for call in step.calls if call.ok]
        call = next((c for c in good if c.result and c.result.effect_id == item["effect_id"]), None)
        call = call or (good[0] if len(good) == 1 else None)
        answer = call.result.result.value if call and call.result and call.result.result else None
        stored = Payload.from_dict(item["result"]).value
        if call is None or not isinstance(answer, dict) or not isinstance(stored, dict):
            continue
        for name in (*tool.identity_fields, *tool.content_fields, tool.effect_id_field):
            if name in answer and answer[name] != stored.get(name):
                text = f"The `result` in read_back has {name} {_show(stored.get(name))}, but the tool returned {_show(answer[name])}."
                yield Part(NOT_MET, text, where + facts.cite(call.ended, "body.result"))


def _side_effect(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    declared = facts.defined("side_effect")
    steps = [step for step in facts.steps if step.calls]
    changed = [step for step in steps if step.wrote]
    if tool.side_effect is SideEffectKind.UNKNOWN:
        looked = any(step.wrote is not None for step in steps)
        found = "It wrote" if changed else "It was not seen to write" if looked else "Nobody could see whether it writes"
        text = f"{tool.name} does not declare its side effect. {found}."
        yield Part(OPEN, text, declared, "side_effect in the definition")
    elif tool.side_effect is SideEffectKind.READ:
        for step in changed:
            names = ", ".join(item["record"] for item in (step.changed or ())[:3])
            text = f"It is declared as a read, but {step.about} changed {names}."
            yield Part(NOT_MET, text, declared + facts.call(step.calls[0]) + facts.seen(step))
        if not steps or any(step.changed is None for step in steps):
            text = "Nobody looked whether the calls changed something."
            yield Part(OPEN, text, declared, "`state`, which shows what the test system holds")
        elif not facts.works:
            yield Part(OPEN, "The example call did not work.", declared, "an example of a call that works")
        else:
            evidence = tuple(ref for step in steps for ref in facts.seen(step))
            yield Part(MET, f"{_count(len(steps), 'call')} changed nothing.", declared + evidence)
    else:
        deleted = [
            (step, item["record"])
            for step in steps
            for item in step.changed or ()
            if item.get("before") is not None and item.get("after") is None and "after" in item
        ]
        if deleted and tool.side_effect is SideEffectKind.WRITE:
            step, record = deleted[0]
            text = f'It is declared as "write", but {step.about} deleted {record}. That is "destructive".'
            yield Part(NOT_MET, text, declared + facts.call(step.calls[0]) + facts.seen(step))
        elif not changed:
            yield Part(OPEN, "No call was seen to write.", declared, "an example whose effect can be seen")
        else:
            text = f"It writes, as declared ({tool.side_effect.value})."
            yield Part(MET, text, declared + facts.seen(changed[0]))


def _permissions(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    refused = next((s for s in facts.of(Probe.AUTH) if s.facts["case"] == NO_PERMISSION), None)
    if refused is not None:
        yield _refusal(facts, refused, refused.calls[0], f"{tool.name} worked with {refused.about.partition('with ')[2]}")
    if facts.opening["policy"] is None:
        asks = f" It asks for {', '.join(tool.permissions)}." if tool.permissions else ""
        text = f"No policy says what {tool.name} may do.{asks}"
        yield Part(OPEN, text, facts.defined("permissions"), "`policy`: the side effects and permissions that you allow")
        return
    policy = Policy.from_dict(facts.opening["policy"])
    evidence = facts.cite(facts.events[1], "body.content.value.policy")
    evidence += facts.defined("permissions") + facts.defined("side_effect")
    extra = [name for name in tool.permissions if name not in policy.permissions]
    if extra:
        yield Part(NOT_MET, f"It asks for {', '.join(extra)}, which the policy does not allow.", evidence)
    if tool.side_effect not in policy.side_effects:
        text = f"The policy does not allow a tool with side effect {tool.side_effect.value!r}."
        yield Part(NOT_MET, text, evidence)
    asked = ", ".join(tool.permissions) or "no permission"
    text = f"The policy allows what it asks for: {tool.side_effect.value}, {asked}."
    if refused is None:
        text += " Whether the system enforces this was not tried."
    yield Part(MET, text, evidence)


def _auth(facts: Facts) -> Iterator[Part]:
    tried = {step.facts["case"]: step for step in facts.of(Probe.AUTH) if step.calls}
    for case in AUTH_CASES:
        step = tried.get(case)
        if step is None:
            text = f"Nobody tried {case} credentials."
            yield Part(OPEN, text, (), f'`auth["{case}"]`: the tool with {case} credentials')
            continue
        what = step.about.partition("with ")[2]
        yield _refusal(facts, step, step.calls[0], f"{facts.tool.name} worked with {what}")
    if not facts.works:
        text = "The example call does not work with good credentials either, so a refusal shows nothing."
        yield Part(OPEN, text, (), "an example of a call that works")
    yield Part(MET, "Missing, wrong and expired credentials were refused without an effect.")


def _rate_limits(facts: Facts) -> Iterator[Part]:
    tool, step = facts.tool, facts.one(Probe.RATE_LIMITED)
    if step is None:
        yield Part(OPEN, "Nobody tried a call over the limit.", (), "`rate_limited`: the tool when it is over its limit")
        return
    call = step.calls[0]
    evidence = facts.call(call) + facts.seen(step)
    if call.ok:
        text = "The call over the limit went through, so it was not limited."
        yield Part(OPEN, text, evidence, "a `rate_limited` function that is really over the limit")
        return
    part = _refusal(facts, step, call, "")
    if part.status is not MET:
        yield part
        return
    if tool.errors.get(call.code) is not ErrorMeaning.NO_EFFECT:
        text = f"Over the limit it fails with {call.code}, which the definition does not mark as no_effect."
        yield Part(NOT_MET, text, evidence + facts.defined("errors"))
    if call.retry is None:
        text = f"Over the limit it fails with {call.code}, but does not say how long to wait."
        yield Part(NOT_MET, text, evidence)
    else:
        text = f"Over the limit it fails with {call.code}, says how long to wait, and writes nothing."
        hint = facts.cite(step.seen_note, "body.content.value.observed.answers")
        yield Part(MET, text, evidence + hint)


def _pagination(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    if tool.pagination is None:
        text = f"{tool.name} does not say whether it returns long lists in pages."
        yield Part(OPEN, text, facts.defined("pagination"), "`pagination` in the definition, or why it does not apply")
        return
    step = facts.one(Probe.PAGES)
    if step is not None:
        yield from _pages(facts, step, tool.pagination.items_field, tool.pagination.next_cursor_field)
    cursor = facts.one(Probe.CURSOR)
    if cursor is not None:
        yield _refusal(facts, cursor, cursor.calls[0], f"{tool.name} accepted {cursor.about}")


def _pages(facts: Facts, step: Step, items_field: str, cursor_field: str) -> Iterator[Part]:
    items: list[tuple[str, int, Call]] = []  # the item, its page and the call
    cursors: list[Any] = []
    for page, call in enumerate(step.calls, 1):
        payload = call.result.result if call.result and call.ok else None
        if payload is None:
            yield Part(NOT_MET, f"Page {page} failed{f' with {call.code}' if call.code else ''}.", facts.call(call))
            return
        value = payload.value
        if payload.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON) or not payload.has(items_field):
            text = f"Page {page} could not be stored whole."
            yield Part(OPEN, text, facts.call(call), "pages of at most 1,000 items and 256 KiB")
            return
        for name in (items_field, cursor_field):
            if not isinstance(value, dict) or name not in value:
                yield Part(NOT_MET, f"Page {page} has no {name}, which the definition names.", facts.call(call))
                return
        if not isinstance(value[items_field], list):
            yield Part(NOT_MET, f"{items_field} on page {page} is not a list.", facts.call(call))
            return
        items += [(canonical_json(item), page, call) for item in value[items_field]]
        cursors.append(value[cursor_field])
    everything = facts.call(*step.calls)
    repeated = _repeated(facts, items)
    if repeated is not None:
        yield repeated
    if cursors[-1] not in (None, ""):
        why = "goes in a circle" if cursors[-1] in cursors[:-1] else "does not end"
        yield Part(NOT_MET, f"The list {why}: page {len(cursors)} still gives a cursor.", everything)
    if len(step.calls) < 2:
        yield Part(OPEN, "The list has only one page.", everything, "an example with more than one page")
    expected = step.facts.get("expected")
    if expected is None or not Payload.from_dict(expected).has():
        text = "Nothing says what the whole list holds."
        yield Part(OPEN, text, everything, "`all_items`: the whole list, to compare the pages with")
        return
    wanted = [canonical_json(item) for item in Payload.from_dict(expected).value]
    got = [text for text, _, _ in items]
    evidence = everything + facts.cite(step.note, "body.content.value.expected")
    lost = [i for i, text in enumerate(wanted, 1) if text not in got]
    if lost:
        text = f"Item {lost[0]} of the list is on no page{f', and so are {len(lost) - 1} more' if lost[1:] else ''}."
        yield Part(NOT_MET, text, evidence)
    elif got != wanted and repeated is None:
        yield Part(NOT_MET, "The pages have other items, or another order, than the list.", evidence)
    else:
        text = f"{len(step.calls)} pages held all {len(wanted)} items once and in order, and a wrong cursor was refused."
        yield Part(MET, text, evidence)


def _repeated(facts: Facts, items: list[tuple[str, int, Call]]) -> Part | None:
    seen: dict[str, tuple[int, Call]] = {}
    for text, page, call in items:
        if text in seen:
            first, earlier = seen[text]
            where = f"pages {first} and {page}" if first != page else f"page {page} twice"
            return Part(NOT_MET, f"The same item is on {where}.", facts.call(earlier, call))
        seen[text] = (page, call)
    return None


# --- Words -----------------------------------------------------------------------------------------------


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _show(value: Any) -> str:
    text = canonical_json(value)
    return text if len(text) <= 60 else f"{text[:57]}..."


CHECKS: dict[str, Callable[[Facts], Iterable[Part]]] = {
    "schema": _schema,
    "output": _output,
    "errors": _errors,
    "timeout": _timeout,
    "idempotency": _idempotency,
    "read_back": _read_back,
    "side_effect": _side_effect,
    "permissions": _permissions,
    "auth": _auth,
    "pagination": _pagination,
    "rate_limits": _rate_limits,
}
