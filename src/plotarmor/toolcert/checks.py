"""Decides the checks of a tool from the events of its test. The same events always give the same checks.

Each check looks at some calls and collects parts. The worst part decides, in the order of `combine`,
and its text and evidence are what the reader sees.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from plotarmor.contract import Effect, Status, canonical_json
from plotarmor.schema import (
    Check,
    ErrorMeaning,
    Event,
    ExternalAction,
    Idempotency,
    NoIdentity,
    Payload,
    PayloadState,
    ResultStatus,
    SideEffectKind,
    combine,
)
from plotarmor.schema.action import normal
from plotarmor.schema.jsonschema import unsupported
from plotarmor.toolcert.facts import Call, Evidence, Facts, Step, is_time, is_valid, listed
from plotarmor.toolcert.lines import check_line, count, not_here, seen_schema, show, upper
from plotarmor.toolcert.plan import Probe, key_like, same_json
from plotarmor.toolcert.probes import new
from plotarmor.toolcert.setup import AUTH_CASES, NO_PERMISSION, Policy

MET, NOT_MET = Status.MET, Status.NOT_MET
OPEN, CONFLICT = Status.NOT_ASSESSED, Status.INCONCLUSIVE
MAX_TEXTS = 3


@dataclass(frozen=True, slots=True)
class Part:
    """`missing` completes "Missing: ..." for a part that could not be assessed."""

    status: Status
    text: str = ""
    evidence: Evidence = ()
    missing: str = ""
    point_id: str | None = None
    setting: str | None = None
    code: str | None = None


@dataclass(frozen=True, slots=True)
class OpenPoint:
    check: str
    tool: str
    id: str
    setting: str | None = None
    code: str | None = None


# --- The checks ------------------------------------------------------------------------------------------


def assess(events: Sequence[Event]) -> tuple[Check, ...]:
    """Every check of a tool, from the recorded events of its test. Raises ContractError if they are
    not the events of such a test."""
    facts = Facts(events)
    return tuple(_check(facts, name, decide) for name, decide in CHECKS.items())


def open_points(events: Sequence[Event]) -> tuple[OpenPoint, ...]:
    """Return stable advice points from ToolCert events without reading report sentences."""
    facts = Facts(events)
    points: list[OpenPoint] = []
    for name, decide in CHECKS.items():
        parts = _parts(facts, name, decide)
        status = combine(part.status for part in parts)
        if status is OPEN and _does_not_apply(facts, name) is not None:
            continue
        for part in parts:
            if part.status is not OPEN and part.point_id != "needs_input_check":
                continue
            point = _point(name, facts.tool.name, part)
            if point is not None and point not in points:
                points.append(point)
    for code in _undeclared_errors(facts):
        point = OpenPoint("errors", facts.tool.name, "needs_error_declaration", "errors", code)
        if point not in points:
            points.append(point)
    return tuple(points)


def _check(facts: Facts, name: str, decide: Callable[[Facts], Iterable[Part]]) -> Check:
    tool = facts.tool
    full = f"toolcert.{name}"
    if facts.gap:
        return Check(full, tool.name, OPEN, facts.gap, missing=("a complete ToolCert record",))
    skipped = list(_left_out(facts, name))
    parts = [*decide(facts), *skipped]
    status = combine(part.status for part in parts)
    reason = _does_not_apply(facts, name)
    # What the test showed counts for more than what the definition says.
    if status is OPEN and reason is not None and not skipped:
        return Check(full, tool.name, Status.NOT_APPLICABLE, reason[0], reason[1])
    worst = [part for part in parts if part.status is status]
    texts = list(dict.fromkeys(part.text for part in worst if part.text))
    more = [f"And {len(texts) - MAX_TEXTS} more like this."] if len(texts) > MAX_TEXTS else []
    evidence = dict.fromkeys(ref for part in worst for ref in part.evidence)
    missing = dict.fromkeys(part.missing for part in worst if part.missing)
    measured, limit = _measured(facts) if name == "timeout" else (None, None)
    summary = " ".join(texts[:MAX_TEXTS] + more)
    return Check(full, tool.name, status, summary, tuple(evidence), tuple(missing), measured, limit)


def _parts(facts: Facts, name: str, decide: Callable[[Facts], Iterable[Part]]) -> list[Part]:
    if facts.gap:
        return [Part(OPEN, facts.gap, missing="a complete ToolCert record", point_id="not_examined")]
    return [*decide(facts), *_left_out(facts, name)]


def _point(check: str, tool: str, part: Part) -> OpenPoint | None:
    if part.point_id is None:
        return None
    return OpenPoint(check, tool, part.point_id, part.setting, part.code)


def _undeclared_errors(facts: Facts) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for step in facts.steps:
        for call in step.calls:
            if call.status is ResultStatus.ERROR and call.code not in (*facts.tool.errors, *_CRASHES):
                found[call.code] = None
    return tuple(found)


def _does_not_apply(facts: Facts, name: str) -> tuple[str, Evidence] | None:
    if name == "auth" and any(step.facts["case"] in AUTH_CASES for step in facts.of(Probe.AUTH)):
        return None
    if name == "rate_limits" and facts.one(Probe.RATE_LIMITED):
        return None
    if name in facts.tool.not_applicable:
        return facts.tool.not_applicable[name], facts.defined(f"not_applicable.{name}")
    if name in ("idempotency", "read_back") and not facts.tool.writes:
        return f"{facts.tool.name} is declared as a read.", facts.defined("side_effect")
    return None


_USES = {
    "schema": (Probe.INVALID, Probe.ODD_KEY, Probe.FIRST, Probe.MINIMAL, Probe.EXAMPLE, Probe.EDGE),
    "output": (Probe.FIRST,),
    "errors": (Probe.FAILURE, Probe.FIRST),
    "timeout": (Probe.FIRST, Probe.SLOW, Probe.LATE),
    "idempotency": (
        Probe.FIRST, Probe.REPEAT, Probe.OTHER_CONTENT, Probe.OTHER_KEY, Probe.PARALLEL, Probe.AGAIN_LATER,
    ),
    "read_back": (Probe.FIRST, Probe.OTHER_IDENTITY, Probe.REPEAT, Probe.OTHER_CONTENT, Probe.OTHER_KEY),
    "side_effect": (Probe.FIRST,),
    "permissions": (Probe.AUTH,),
    "auth": (Probe.AUTH,),
    "pagination": (Probe.PAGES, Probe.CURSOR),
    "rate_limits": (Probe.RATE_LIMITED,),
}


def _left_out(facts: Facts, name: str) -> Iterator[Part]:
    if facts.stopped is not None:
        yield Part(OPEN, "The test did not finish.", facts.cite(facts.stopped), "a complete test", point_id="not_examined")
    for event, note in facts.left_out:
        if set(note["left_out"]) & set(_USES.get(name, ())):
            what = note.get("about") or "A part of the test"
            text = f"{upper(what)} was left out: {note['why']}."
            yield Part(OPEN, text, facts.cite(event), f"{what}, which was left out", point_id="not_examined")


def _schema(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    unknown = unsupported(tool.input_schema)
    if unknown:
        text = f"ToolCert cannot decide {', '.join(unknown)} in the input schema."
        yield Part(
            OPEN, text, facts.defined("input_schema"), f"an input schema without {', '.join(unknown)}",
            point_id="needs_input_schema", setting="input_schema",
        )
    first = facts.one(Probe.FIRST)
    if first is not None and not first.calls[0].ok:
        yield _example_fails(facts, first.calls[0])
    for step in facts.of(Probe.EXAMPLE, Probe.PARALLEL):
        if step.probe == Probe.PARALLEL and not step.facts.get("example"):
            continue
        failed = next((call for call in step.calls if not call.ok and call.status is not None), None)
        if failed is not None and not any(call.ok for call in step.calls) and facts.works:
            yield Part(NOT_MET, f"{upper(step.about)} should work, but failed with {failed.code}.", facts.call(failed))
    yield from _allowed(facts)
    invalid = facts.of(Probe.INVALID)
    if not invalid:
        text = "The input schema allows everything, so there is no wrong call to try."
        yield Part(OPEN, text, facts.defined("input_schema"), "an input schema that says what the tool takes", point_id="needs_input_schema", setting="input_schema")
    if facts.opening.get("from_hints"):
        yield from _hints_only(facts, invalid)
    for step in invalid:
        if step.calls:
            yield _wrong_input(facts, step)
    if facts.works:
        good = [call for step in facts.steps for call in step.calls if is_valid(step) and call.ok]
        text = (
            f"{count(len(good), 'valid call')} worked, and {count(len(invalid), 'wrong call')} "
            f"{'was' if len(invalid) == 1 else 'were'} refused without an effect."
        )
        if any(step.calls and step.calls[0].ok for step in facts.of(Probe.ODD_KEY)):
            text = (
                f"{count(len(good), 'valid call')} worked, and wrong calls were refused without an effect. Only a key "
                "of a wrong type went through, and it held like any other key."
            )
        yield Part(MET, text, facts.call(good[0]))


# Errors that Python raises for a mistake in the code of a tool, and that nobody raises to say no.
_CRASHES = (
    "TypeError", "KeyError", "IndexError", "AttributeError", "NameError", "UnboundLocalError", "ZeroDivisionError",
    "AssertionError", "RecursionError", "NotImplementedError",
)  # fmt: skip


def _allowed(facts: Facts) -> Iterator[Part]:
    """Calls that ToolCert made up and that the schema allows. The tool may still say no, as a shop does to
    a refund that is too large. It may not break, or call the input wrong."""
    tool = facts.tool
    if not facts.works:
        return
    for step in facts.of(Probe.MINIMAL, Probe.EDGE):
        call = step.calls[0] if step.calls else None
        if call is None or call.status is not ResultStatus.ERROR:
            continue
        evidence = facts.call(call) + facts.defined("input_schema")
        if call.code in _CRASHES and call.code not in tool.errors:
            text = f"The schema allows {step.about}, but {tool.name} broke with {call.code}."
            yield Part(NOT_MET, text, evidence)
        elif step.probe == Probe.EDGE:
            same = [other for other in facts.of(Probe.INVALID) if other.facts["field"] == step.facts["field"]]
            if any(_same_refusal(call, other.calls[0]) for other in same if other.calls):
                text = f"The schema allows {step.about}, but {tool.name} refused it like a wrong value, with {call.code}."
                yield Part(NOT_MET, text, evidence)
        else:
            never = _never_left_out(facts)
            if never:
                names = " and ".join(never)
                text = f"The schema says that {names} may be left out, but without it the call failed with {call.code}."
                line = f'"required" with {names} in input_schema, or an example that works without {names}'
                yield Part(OPEN, text, evidence, line, point_id="needs_input_schema", setting="input_schema")

def _same_refusal(call: Call, wrong: Call) -> bool:
    """The same code and the same sentence, apart from the numbers in it."""
    if call.result is None or wrong.result is None or not call.result.error or not wrong.result.error:
        return False
    ours, theirs = (re.sub(r"[-\d.]+", "#", r.error.message) for r in (call.result, wrong.result))  # type: ignore[union-attr]
    return call.code == wrong.code and ours == theirs


def _never_left_out(facts: Facts) -> list[str]:
    """Optional fields of the example that no working call went without."""
    required = facts.tool.input_schema.get("required", ())
    good = [c.made.arguments.value or {} for s in facts.steps if is_valid(s) for c in s.calls if c.ok]
    first = facts.one(Probe.FIRST)
    names = (first.calls[0].made.arguments.value or {}) if first else {}
    return [n for n in names if n not in (*required, facts.tool.key_argument) and all(n in sent for sent in good)]


def _only_a_hint(facts: Facts, step: Step) -> bool:
    """A wrong type went through, and only the type hint of the function says that it is wrong."""
    known = step.facts["field"] in facts.tool.input_schema.get("properties", {})
    return bool(facts.opening.get("from_hints")) and known and step.calls[0].ok


def _hints_only(facts: Facts, invalid: list[Step]) -> Iterator[Part]:
    taken = [s for s in invalid if s.calls and _only_a_hint(facts, s) and s.facts["field"] != facts.tool.key_argument]
    if not taken:
        return
    what = " and ".join(step.about.removeprefix("a call with ") for step in taken)
    text = (
        f"{facts.tool.name} took {what}{', and wrote it' if any(step.wrote for step in taken) else ''}. Python does not "
        "check type hints, and a model can send anything."
    )
    rules = facts.tool.input_schema["properties"]
    evidence = tuple(ref for step in taken for ref in facts.call(step.calls[0]) + facts.seen(step))
    for line in dict.fromkeys(check_line(facts.tool, step, rules[step.facts["field"]]) for step in taken):
        yield Part(
            OPEN, text, evidence, f"in the function: `{line}`" if line else "an input check in the function",
            point_id="needs_input_check", code=line or None,
        )


def _wrong_input(facts: Facts, step: Step) -> Part:
    tool, call, name = facts.tool, step.calls[0], step.facts["field"]
    if not call.ok:
        return _refusal(facts, step, call, "")
    evidence = facts.call(call) + facts.seen(step)
    if name == tool.key_argument:
        following = facts.steps[facts.steps.index(step) + 1 :]
        if following and following[0].probe == Probe.ODD_KEY and following[0].calls:
            again = following[0]
            evidence += facts.call(again.calls[0]) + facts.seen(again)
            if again.wrote_again is not None and same_json(
                again.calls[0].made.arguments.to_dict(), call.made.arguments.to_dict()
            ):
                if not again.wrote_again:
                    return Part(MET, "", evidence)
                text = f"{tool.name} accepted {step.about}, and the same key again had a second effect."
                return Part(NOT_MET, text, evidence)
        return Part(OPEN, f"Nobody could check the repeat of {step.about}.", evidence, "the effect of that repeat", point_id="needs_effect", setting="state")
    what = f"{tool.name} accepted {step.about}{', and it had an effect' if step.wrote else ''}."
    rule = tool.input_schema.get("properties", {}).get(name, {})
    line = check_line(tool, step, rule)
    if _only_a_hint(facts, step):
        return Part(MET, "", evidence)  # `_hints_only` tells about all of them together
    if name == key_like(tool):
        return Part(NOT_MET, f"{what} It takes {name} and does nothing with it: leave it out of input_schema.", evidence)
    fix = f"Add to the tool: `{line}`." if line else "Refuse this input in the tool."
    if line and any(word in step.about for word in ("below the", "above the", "not allowed", "too ")):
        fix += " Or widen the input schema."
    return Part(NOT_MET, f"{what} {fix}", evidence, point_id="needs_input_check", code=line or None)


def _example_fails(facts: Facts, call: Call) -> Part:
    how = "did not end" if call.status is None else f"failed with {call.code}"
    if facts.opening["example_given"]:
        return Part(NOT_MET, f"The example call should work, but it {how}.", facts.call(call))
    text = f"No example was given, and the call that ToolCert made up {how}."
    return Part(
        OPEN, text, facts.call(call), "`examples=[{...}]`: the arguments of a call that works",
        point_id="needs_example", setting="examples",
    )


def _refusal(facts: Facts, step: Step, call: Call, accepted: str) -> Part:
    """The call must fail, not hang or time out, and must not write."""
    evidence = facts.call(call) + facts.seen(step)
    if call.ok:
        wrote = ", and it had an effect" if step.wrote else ""
        return Part(NOT_MET, f"{accepted}{wrote}.", evidence)
    if step.wrote:
        return Part(NOT_MET, f"{facts.tool.name} refused {step.about}, but wrote all the same.", evidence)
    if step.probe in (Probe.AUTH, Probe.RATE_LIMITED) and not step.seen.get("ran"):
        text = f"Python rejected the arguments for {step.about} before the hook ran."
        return Part(OPEN, text, evidence + facts.cite(step.seen_note), "a hook with the tool's arguments", point_id="needs_hook", setting="hook")
    if call.status is not ResultStatus.ERROR:
        text = f"{facts.tool.name} gave no answer to {step.about}, so nobody knows if it was refused."
        return Part(OPEN, text, evidence, f"an answer to {step.about}", point_id="needs_answer", setting="answer")
    if step.wrote is None and facts.tool.writes:
        text = f"{facts.tool.name} refused {step.about}, but nobody can see whether it wrote something."
        return Part(OPEN, text, evidence, _STATE, point_id="needs_state", setting="state", code=_STATE.removeprefix("`").partition("`")[0])
    return Part(MET, "", evidence)


def _state_gap(facts: Facts) -> str:
    fields = sorted({item["problem"] for step in facts.steps for item in step.changed or () if item.get("problem")})
    return "ToolCert cannot compare state fields: " + "; ".join(fields)


_STATE = "`state=lambda: {\"records\": my_records}`: all records of the test system, each with an `id`"


def _output(facts: Facts) -> Iterator[Part]:
    gaps = facts.answer_gaps()
    if gaps:
        yield Part(
            OPEN, "ToolCert cannot assess answers with missing fields: " + "; ".join(gaps), (),
            "a complete stored answer", point_id="needs_output_answer", setting="output",
        )
    schema = facts.tool.output_schema
    if schema is None:
        text = f"{facts.tool.name} does not say what it returns."
        yield Part(
            OPEN, text, facts.defined("output_schema"), f"`output_schema={seen_schema(facts)}`",
            point_id="needs_output_schema", setting="output_schema", code=seen_schema(facts),
        )
        yield from _echo(facts)
        return
    unknown = unsupported(schema)
    if unknown:
        text = f"ToolCert cannot decide {', '.join(unknown)} in the output schema."
        yield Part(
            OPEN, text, facts.defined("output_schema"), f"an output schema without {', '.join(unknown)}",
            point_id="needs_output_schema", setting="output_schema",
        )
    good = [(step, call) for step in facts.steps if is_valid(step) for call in step.calls if call.ok]
    if not good:
        yield Part(OPEN, "No call worked.", (), "a call that works", point_id="needs_example", setting="examples")
    for step, call in good:
        if call.problems:
            text = f"An answer breaks the output schema: {'; '.join(call.problems)}."
            where = facts.cite(step.seen_note, "body.content.value.observed.answers")
            yield Part(NOT_MET, text, facts.cite(call.ended, "body.result") + where)
        else:
            text = f"All {count(len(good), 'answer')} had the declared form."
            yield Part(MET, text, facts.cite(call.ended, "body.result"))
    yield from _echo(facts)


def _echo(facts: Facts) -> Iterator[Part]:
    """An answer to a write that names another thing or another amount than the call."""
    tool = facts.tool
    for step in facts.steps:
        # A key with different content can return the original answer.
        if not is_valid(step) or (step.probe == Probe.OTHER_CONTENT and tool.idempotency is Idempotency.KEY):
            continue
        for call in step.calls:
            answer = call.result.result.value if call.result and call.result.result else None
            sent = call.made.arguments.value
            if not call.ok or not isinstance(answer, dict) or not isinstance(sent, dict):
                continue
            for name in (*tool.identity_fields, *tool.content_fields):
                if name in answer and name in sent and not _alike(answer[name], sent[name]):
                    text = f"{upper(step.about)} had {name} {show(sent[name])}, but the answer says {show(answer[name])}."
                    yield Part(NOT_MET, text, facts.call(call))


def _alike(a: Any, b: Any) -> bool:
    """A system may tidy up a text, or give a number as text. It may not change it."""
    if isinstance(a, str) and isinstance(b, str) and is_time(a) and is_time(b):
        start, end = (datetime.fromisoformat(text) for text in (a, b))
        if (start.tzinfo is None) == (end.tzinfo is None):
            return start == end
        return start.replace(tzinfo=None) == end.replace(tzinfo=None)
    if isinstance(a, (str, int, float)) and isinstance(b, (str, int, float)):
        ours, theirs = (str(normal(value)).strip().casefold() for value in (a, b))
        return ours == theirs
    return type(a) is not type(b) or same_json(normal(a), normal(b))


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
        lines = ", ".join(f'"{code}": {{...}}' for code in open_codes)
        where = facts.defined("errors")
        yield Part(
            OPEN, text, where, f"`failures={{{lines}}}`: the arguments of a call that ends with each",
            point_id="needs_failure_example", setting="failures", code=lines,
        )
    elif not some:
        line = '`failures={"not_found": {...}}`: an error code, and the arguments of a call that ends with it'
        yield Part(OPEN, "No call failed.", (), line, point_id="needs_failure_example", setting="failures")


def _error(facts: Facts, step: Step, call: Call) -> Iterator[Part]:
    tool, evidence = facts.tool, facts.call(call) + facts.seen(step)
    if not call.code.strip():
        yield Part(NOT_MET, f"{upper(step.about)} failed without an error code.", evidence)
        return
    expected = step.facts.get("code") if step.probe == Probe.FAILURE else None
    if expected is not None and call.code != expected:
        text = f"{upper(step.about)} failed with {call.code} instead."
        yield Part(NOT_MET, text, evidence)
    elif tool.errors.get(call.code) is ErrorMeaning.NO_EFFECT and step.wrote and not any(c.ok for c in step.calls):
        text = f"{call.code} is declared to have no effect, but {step.about} wrote something and failed with it."
        yield Part(NOT_MET, text, evidence + facts.defined(f"errors.{call.code}" if "." not in call.code else "errors"))
    else:
        yield Part(MET, _errors_met(facts), evidence)


def _errors_met(facts: Facts) -> str:
    text = "Every failure was reported as one."
    if any(meaning is ErrorMeaning.NO_EFFECT for meaning in facts.tool.errors.values()):
        text += " No error that is declared to have no effect had one."
    unlisted: dict[str, bool] = {}
    for step in facts.steps:
        for call in step.calls:
            if call.status is ResultStatus.ERROR and call.code not in (*facts.tool.errors, *_CRASHES):
                unlisted[call.code] = unlisted.get(call.code, True) and step.wrote is False
    safe = [code for code, quiet in unlisted.items() if quiet]
    if facts.tool.writes and safe:
        lines = ", ".join(f'"{code}": "no_effect"' for code in safe)
        text += (
            f" {' and '.join(safe)} had no effect here and is not declared, so the Shield treats it as if it might "
            f"have had one. If it never has, add `errors={{{lines}}}`."
        )
    return text


def _false_success(facts: Facts) -> Iterator[Part]:
    """A write that says it worked and wrote nothing."""
    tool, first = facts.tool, facts.one(Probe.FIRST)
    if not tool.writes or first is None or not first.calls[0].ok or first.wrote is not False or _late(facts):
        return
    evidence = facts.call(first.calls[0]) + facts.seen(first)
    if tool.idempotency is Idempotency.NATURAL and any(step.wrote for step in facts.of(Probe.INVALID)):
        text = "The example call changed nothing, because a wrong call had done the same before. Repair that first."
        yield Part(OPEN, text, evidence, "a tool that refuses the wrong call", point_id="needs_input_check", setting="input_schema")
    elif tool.idempotency is Idempotency.NATURAL:
        text = "The example call changed nothing. It may ask for what is already there."
        yield Part(OPEN, text, evidence, "an example that changes something", point_id="needs_example", setting="examples")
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
        yield Part(
            OPEN, f"{tool.name} declares no timeout_ms.", facts.defined("timeout_ms"),
            "`timeout_ms=30_000`: the longest time in milliseconds that one call can still be writing",
            point_id="needs_timeout", setting="timeout_ms", code="30_000",
        )
        return
    for step, call in calls:
        took = call.result.duration_ms if call.result else None
        if call.hung:
            text = f"{upper(step.about)} had not ended after {facts.opening['patience_ms']} ms. It declares {limit} ms."
            evidence = facts.cite(call.started) + facts.cite(step.seen_note, "body.content.value.observed.answers")
            yield Part(NOT_MET, text, evidence + facts.defined("timeout_ms"))
        elif call.status is None:
            text = f"{upper(step.about)} returned something that does its work later, so nobody knows when it ends."
            yield Part(NOT_MET, text, facts.cite(call.started))
        elif took is not None and took > limit:
            text = f"{upper(step.about)} took {took} ms. It declares {limit} ms."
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
        if slow and not slow.seen.get("ran"):
            text = "Python rejected the arguments before the slow hook ran."
            yield Part(OPEN, text, facts.cite(slow.seen_note), "a slow hook with the tool's arguments", point_id="needs_timeout_hook", setting="slow")
        most = _measured(facts)[0]
        took_most = f"{most} ms" if most else "less than 1 ms"
        text = f"The slowest of {count(len(calls), 'call')} took {took_most}. It declares {limit} ms."
        if tool.writes and any(step.wrote is not None for step in facts.steps):
            text += " Nothing was written later."
        text += " This includes a slow system." if slow else " The system was never slow: no `slow` hook was given."
        last = facts.of(Probe.LATE)
        evidence = facts.cite(slowest.ended, "body.duration_ms") + facts.defined("timeout_ms")
        yield Part(MET, text, evidence + (facts.cite(last[-1].note) if last else ()))


def _idempotency(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    if not tool.writes:
        return
    if any(step.uncertain for step in facts.steps):
        yield Part(OPEN, _state_gap(facts), (), _STATE, point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}")
        return
    first, repeat = facts.one(Probe.FIRST), facts.one(Probe.REPEAT)
    counted = [step for step in facts.of(*_USES["idempotency"]) if step.calls]
    if counted and any(step.note.seq <= counted[-1].note.seq for step, _, _ in _late(facts)):
        yield Part(OPEN, "Effects appeared late, so they cannot be counted.", (), "effects that are visible in time", point_id="needs_effect", setting="state")
        return
    if first is None or not first.calls[0].ok:
        yield Part(
            OPEN, "The example call did not work.", (), "`examples=[{...}]`: the arguments of a call that works",
            point_id="needs_example", setting="examples",
        )
        return
    if not first.wrote:
        missing = "an example that changes something" if first.wrote is False else _STATE
        point_id = "needs_example" if first.wrote is False else "needs_state"
        setting = "examples" if first.wrote is False else "state"
        code = None if first.wrote is False else "lambda: {\"records\": my_records}"
        yield Part(
            OPEN, "No effect of the example call was seen, so none can be counted.", facts.seen(first), missing,
            point_id=point_id, setting=setting, code=code,
        )
        return
    if len(first.new or ()) > 1:
        text = f"One call had {len(first.new or ())} effects."
        yield Part(NOT_MET, text, facts.call(first.calls[0]) + facts.seen(first))
    if repeat is None or repeat.wrote_again is None:
        yield Part(OPEN, "Nobody could check the repeat.", (), "the effect of the repeat", point_id="needs_effect", setting="state")
        return
    again = repeat.wrote_again
    evidence = facts.call(first.calls[0], repeat.calls[0]) + facts.seen(repeat) + facts.defined("idempotency")
    loose = repeat.facts.get("loose_key")
    if again and repeat.new is not None and not repeat.new:
        text = "The second call changed records, but read_back lists no second effect. One of the two is wrong."
        yield Part(CONFLICT, text, evidence)
    elif again and loose is not None and repeat.calls[0].made.arguments.has(loose):
        text = f"{tool.name} takes {loose} and ignores it: the same {loose} had a second effect. Let it stop a repeat, or leave it out of input_schema."
        yield Part(NOT_MET, text, evidence)
    elif tool.idempotency in (Idempotency.UNKNOWN, Idempotency.NONE):
        yield _unsafe(facts, repeat, evidence)
    elif again:
        how = "with the same key " if tool.idempotency is Idempotency.KEY else ""
        text = f"The same call {how}had a second effect. It declares {tool.idempotency.value!r}."
        yield Part(NOT_MET, text, evidence)
    else:
        yield Part(MET, _promise(facts, repeat.calls[0]), evidence)
        yield from _other_repeats(facts, first)


def _promise(facts: Facts, repeat: Call) -> str:
    """Only what was tried."""
    later = [step for step in facts.of(Probe.AGAIN_LATER) if step.calls]
    tried = ["not again"]
    keyed = facts.tool.idempotency is Idempotency.KEY
    if keyed and facts.one(Probe.OTHER_CONTENT):
        tried.append("not with other content")
    if facts.one(Probe.PARALLEL):
        tried.append("not twice at once")
    if keyed and later:
        keys = {
            c.made.idempotency_key for s in facts.steps for c in s.calls
            if c.ok and s.note.seq < later[0].note.seq and c.made.idempotency_key
        }  # fmt: skip
        tried.append(f"not after {count(len(keys) - 1, 'newer key')}")
        if any(step.facts.get("wait_ms") for step in later):
            tried.append(f"not {max(step.facts.get('wait_ms') or 0 for step in later)} ms later")
    elif later:
        tried.append("not after a call about another thing")
    text = f"The same {'key' if keyed else 'call'} never had a second effect: {', '.join(tried)}."
    if keyed and not any(step.facts.get("wait_ms") for step in later):
        text += " How long it remembers a key was not tried: say it with `key_lasts_ms`."
    if repeat.code:
        # The Shield lets every call of such a tool through, so nobody else gives a better answer.
        text += f" But the repeat fails with {repeat.code}, also when only the first answer was lost."
    return text


def _unsafe(facts: Facts, repeat: Step, evidence: Evidence) -> Part:
    """A tool that promises nothing about a repeat. So nothing is broken, but the Shield must know it."""
    tool, again = facts.tool, repeat.wrote_again
    declared = tool.idempotency is Idempotency.NONE
    if again is None:
        return Part(
            OPEN, "Nobody can see whether the second call had an effect.", evidence, _STATE,
            point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}",
        )
    if again:
        text = "The same call again has a second effect" + (", as declared." if declared else ". It promises nothing else.")
        if not tool.identity_fields:
            names = [*tool.input_schema.get("required", ()), *tool.input_schema.get("properties", {}), "order_id"]
            name = next((name for name in names if name.endswith("_id")), names[0])
            line = f'`identity_fields="{name}"`: the arguments that say what is acted on'
            return Part(
                OPEN, f"{text} Nothing says which calls are the same, so the Shield cannot stop one.", evidence, line,
                point_id="needs_identity_fields", setting="identity_fields", code=name,
            )
        return Part(MET, f"{text} The Shield has to stop it: turn on guard mode.", evidence)
    if declared:
        return Part(MET, "The same call again had no second effect. The tool is safer than it declares.", evidence)
    if repeat.calls[0].code:
        text = f"The same call again had no second effect, but failed with {repeat.calls[0].code}. In guard mode the Shield answers it."
        return Part(MET, text, evidence)
    loose = repeat.facts.get("loose_key")
    hint = f'`key_argument="{loose}"`' if loose else '`idempotency="natural"`, if that is always so'
    return Part(MET, f"The same call again had no second effect. You can declare that: {hint}.", evidence)


def _count_effects(step: Step, first: Step) -> int | None:
    """How many times the call took effect. Without read_back, the records that the first call added are
    the measure. None: nobody can tell."""
    if step.uncertain or first.uncertain:
        return None
    if step.new is not None:
        return len(step.new)
    if step.changed is None or first.changed is None:
        return None
    added, once = (sum("after" in i and i.get("before") is None for i in s.changed or ()) for s in (step, first))
    if not once:  # it changes records that are there, and doing that twice at once cannot be seen
        return None if step.changed else 0
    return -(-added // once)


def _increased(before: Any, after: Any) -> bool:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    return any(
        isinstance(before.get(name), (int, float))
        and not isinstance(before.get(name), bool)
        and isinstance(after.get(name), (int, float))
        and not isinstance(after.get(name), bool)
        and after[name] > before[name]
        for name in before.keys() & after.keys()
    )


def _other_repeats(facts: Facts, first: Step) -> Iterator[Part]:
    keyed = facts.tool.idempotency is Idempotency.KEY
    content, twice = facts.one(Probe.OTHER_CONTENT), facts.one(Probe.PARALLEL)
    if keyed and content is None and facts.tool.content_fields:
        text = "Nobody tried the same key with other content."
        yield Part(
            OPEN, text, facts.defined("content_fields"), "another example with the same identity and other content",
            point_id="needs_second_example", setting="examples",
        )
    if keyed and content is not None:
        evidence = facts.call(content.calls[0]) + facts.seen(content)
        if content.wrote_again is None:
            yield Part(
                OPEN, "Nobody could check the call with other content.", evidence, _STATE,
                point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}",
            )
        elif content.wrote_again:
            yield Part(NOT_MET, "The same key with other content had a second effect.", evidence)
        else:
            yield Part(MET, "", evidence)
    for step in facts.of(Probe.AGAIN_LATER):
        if step.calls:
            evidence = facts.call(first.calls[0], step.calls[0]) + facts.seen(step)
            what = step.about.removeprefix("the first call again")
            text = f"The first call had a second effect when it was sent again{what}."
            if step.wrote_again is None:
                yield Part(
                    OPEN, f"Nobody could check {step.about}.", evidence, _STATE,
                    point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}",
                )
                continue
            if not keyed and twice is not None:
                evidence += facts.seen(first) + facts.seen(twice)
                if step.restores(first, twice):
                    continue
            yield Part(NOT_MET, text, evidence) if step.wrote_again else Part(MET, "", evidence)
    if twice is None:
        return
    evidence = facts.call(*twice.calls) + facts.seen(twice)
    count = _count_effects(twice, first)
    if count is None and facts.tool.idempotency is Idempotency.NATURAL and twice.changed is not None:
        if any(_increased(item.get("before"), item.get("after")) for item in twice.changed):
            text = "Two calls at once were made, but nobody could count their effects."
            yield Part(
                OPEN, text, evidence, "`state` or `read_back`: evidence that counts each effect",
                point_id="needs_effect_count", setting="state",
            )
        else:
            yield Part(MET, "", evidence)
    elif count is None:
        text = "Two calls at once were made, but nobody could count their effects."
        yield Part(
            OPEN, text, evidence, "`state` or `read_back`: evidence that counts each effect",
            point_id="needs_effect_count", setting="state",
        )
    elif count > 1:
        yield Part(NOT_MET, f"The same call twice at once had {count} effects.", evidence)
    elif not count:
        text = "Two calls at once had no effect, so they show nothing."
        yield Part(
            OPEN, text, evidence, "a second item in `examples`, about another thing, that works",
            point_id="needs_second_example", setting="examples",
        )
    else:
        yield Part(MET, "", evidence)


def _read_back(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    gaps = facts.answer_gaps()
    if gaps:
        yield Part(
            OPEN, "ToolCert cannot compare a replay with an incomplete answer: " + "; ".join(gaps), (),
            "a complete stored answer", point_id="needs_output_answer", setting="output",
        )
        return
    if any(step.uncertain for step in facts.steps):
        yield Part(OPEN, _state_gap(facts), (), _STATE, point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}")
        return
    if not tool.writes:
        return
    if tool.read_back is None:
        repeat = facts.one(Probe.REPEAT)
        if tool.idempotency is Idempotency.NATURAL and repeat is not None and repeat.wrote_again is False:
            text = "It has no read_back and needs none: after a lost answer the call can simply be made again."
            yield Part(MET, text, facts.defined("read_back") + facts.defined("idempotency") + facts.seen(repeat))
            return
        text = f"{tool.name} has no read_back, so after a lost answer nobody can tell whether it wrote."
        wanted = ", ".join(tool.identity_fields) or "what is acted on"
        yield Part(
            OPEN, text, facts.defined("read_back"), f"`read_back=find`: a function that gets {{{wanted}}} and returns all such records of the test system",
            point_id="needs_read_back", setting="read_back", code="find",
        )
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
        if problem and step.probe not in (Probe.INVALID, Probe.FAILURE):
            text = f"read_back failed with {problem}. The log names the line."
            yield Part(OPEN, text, facts.cite(step.seen_note or step.note), "a list of effects from read_back", point_id="needs_read_back", setting="read_back")
        if step.after is None or not is_valid(step):
            continue
        yield from _listing(facts, step)
        for effect in step.new or ():
            found_any = True
            yield _effect(facts, step, effect)
        yield from _replays(facts, step)
    if not found_any:
        yield Part(OPEN, "No call had an effect that read_back could list.", (), "an example that changes something", point_id="needs_example", setting="examples")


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
    if step.changed and not step.new and step.probe in (Probe.FIRST, Probe.OTHER_KEY, Probe.EXAMPLE, Probe.EDGE):
        text = f"{upper(step.about)} changed records, but read_back does not list the effect."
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
        return Part(OPEN, text, evidence, f"{', '.join(hidden)} in the record", point_id="needs_state", setting="state")
    try:
        sent = ExternalAction.of(facts.context, tool, made.arguments.value)
        found = ExternalAction.of(facts.context, tool, effect.fields)
    except NoIdentity as error:
        return Part(NOT_MET, f"read_back lists an effect that does not say what it is about: {error}.", evidence)
    for name in named:
        ours, theirs = ({**action.identity, **action.content}[name] for action in (sent, found))
        # What the call left out, the tool may choose. For the Shield it must be there all the same.
        if ours is not None and not same_json(ours, theirs):
            text = f"read_back lists an effect with {name} {show(theirs)}, but the call had {show(ours)}."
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
            yield Part(OPEN, text, where, "the `result` of an effect in read_back", point_id="needs_read_back", setting="read_back")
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
            if name in answer and not same_json(answer[name], stored.get(name)):
                text = f"The `result` in read_back has {name} {show(stored.get(name))}, but the tool returned {show(answer[name])}."
                yield Part(NOT_MET, text, where + facts.cite(call.ended, "body.result"))


def _side_effect(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    declared = facts.defined("side_effect")
    steps = [step for step in facts.steps if step.calls]
    changed = [step for step in steps if step.wrote]
    if tool.side_effect is SideEffectKind.UNKNOWN:
        looked = any(step.new is not None or step.changed is not None for step in steps)
        found = "It wrote" if changed else "It was not seen to write" if looked else "Nobody could see whether it writes"
        text = f"{tool.name} does not declare its side effect. {found}."
        line = '`side_effect="write"`' if changed else '`side_effect="write"`, or "read" if it never writes'
        code = "write" if changed or not looked else "read"
        yield Part(
            OPEN, text, declared, line, point_id="needs_side_effect", setting="side_effect", code=code,
        )
    elif tool.side_effect is SideEffectKind.READ:
        for step in changed:
            names = ", ".join(item["record"] for item in (step.changed or ())[:3])
            text = f"It is declared as a read, but {step.about} changed {names}."
            text += ' If that is meant, declare `side_effect="write"`.'
            yield Part(NOT_MET, text, declared + facts.call(step.calls[0]) + facts.seen(step))
        if any(step.uncertain for step in steps):
            yield Part(OPEN, _state_gap(facts), declared, _STATE, point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}")
        elif not steps or any(step.changed is None for step in steps):
            text = "Nobody looked whether the calls changed something."
            yield Part(OPEN, text, declared, _STATE, point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}")
        elif not facts.works:
            yield Part(
                OPEN, "The example call did not work.", declared, "an example of a call that works",
                point_id="needs_example", setting="examples",
            )
        else:
            evidence = tuple(ref for step in steps for ref in facts.seen(step))
            yield Part(MET, f"{count(len(steps), 'call')} changed nothing.", declared + evidence)
    else:
        deleted = [
            (step, item["record"])
            for step in steps
            for item in step.changed or ()
            if item.get("before") is not None and item.get("after") is None and "after" in item
        ]
        if deleted and tool.side_effect is SideEffectKind.WRITE:
            step, record = deleted[0]
            text = f'It is declared as "write", but {step.about} deleted {record}. Declare `side_effect="destructive"`.'
            yield Part(NOT_MET, text, declared + facts.call(step.calls[0]) + facts.seen(step))
        elif any(step.uncertain for step in steps):
            yield Part(OPEN, _state_gap(facts), declared, _STATE, point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}")
        elif tool.side_effect is SideEffectKind.WRITE and any(step.changed is None for step in steps):
            yield Part(OPEN, "Without state, read_back cannot rule out a deletion.", declared, _STATE, point_id="needs_state", setting="state", code="lambda: {\"records\": my_records}")
        elif not changed:
            yield Part(OPEN, "No call was seen to write.", declared, "an example whose effect can be seen", point_id="needs_example", setting="examples")
        else:
            text = f"It writes, as declared ({tool.side_effect.value})."
            yield Part(MET, text, declared + facts.seen(changed[0]))


def _permissions(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    refused = next((s for s in facts.of(Probe.AUTH) if s.calls and s.facts["case"] == NO_PERMISSION), None)
    if refused is not None:
        yield _refusal(facts, refused, refused.calls[0], f"{tool.name} worked with {refused.about.partition('with ')[2]}")
    if facts.opening["policy"] is None:
        if not tool.permissions:
            yield Part(MET, "It asks for no permission, and you gave no policy.", facts.defined("permissions"))
            return
        text = f"It asks for {', '.join(tool.permissions)}, and no policy says whether it may."
        line = f"`policy=Policy(side_effects=({tool.side_effect.value!r},), permissions={tool.permissions!r})`, if you allow that"
        yield Part(OPEN, text, facts.defined("permissions"), line, point_id="needs_permission_policy", setting="policy", code=line)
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
    untried = [case for case in AUTH_CASES if case not in tried]
    if untried:
        text = f"Nobody tried it with {' or '.join(untried)} credentials."
        hooks = "{" + ", ".join(f'"{case}": function' for case in untried) + "}"
        yield Part(
            OPEN, text, (), not_here("auth", "It has no login.", f"`auth={hooks}`: the tool with such credentials"),
            point_id="needs_auth", setting="auth", code=hooks,
        )
    for step in (tried[case] for case in AUTH_CASES if case in tried):
        what = step.about.partition("with ")[2]
        yield _refusal(facts, step, step.calls[0], f"{facts.tool.name} worked with {what}")
    if not facts.works:
        text = "The example call does not work with good credentials either, so a refusal shows nothing."
        yield Part(OPEN, text, (), "an example of a call that works", point_id="needs_example", setting="examples")
    yield Part(MET, "Missing, wrong and expired credentials were refused without an effect.")


def _rate_limits(facts: Facts) -> Iterator[Part]:
    step = facts.one(Probe.RATE_LIMITED)
    if step is None:
        line = not_here("rate_limits", "It has no limit.", "`rate_limited=function`: the tool when it is over its limit")
        yield Part(OPEN, "Nobody tried a call over the limit.", (), line, point_id="needs_rate_limit", setting="rate_limited", code=line)
        return
    call = step.calls[0]
    evidence = facts.call(call) + facts.seen(step)
    if call.ok:
        text = (
            "You said that this call is over the limit, but it went through. If the tool waits by itself until it "
            'may go on, say so: `not_applicable={"rate_limits": "It waits by itself."}`, and leave out `rate_limited`.'
        )
        yield Part(NOT_MET, text, evidence)
        return
    part = _refusal(facts, step, call, "")
    if part.status is not MET:
        yield part
        return
    if call.retry is None:
        text = f"Over the limit it fails with {call.code}, but does not say how long to wait. Say it in the message, such as \"Retry after 30 seconds.\""
        yield Part(NOT_MET, text, evidence)
    else:
        text = f"Over the limit it fails with {call.code}, says how long to wait, and writes nothing."
        hint = facts.cite(step.seen_note, "body.content.value.observed.answers")
        yield Part(MET, text, evidence + hint)


def _pagination(facts: Facts) -> Iterator[Part]:
    tool = facts.tool
    if tool.pagination is None:
        text = f"{tool.name} does not say whether it returns long lists in pages."
        yield Part(
            OPEN, text, facts.defined("pagination"), not_here("pagination", "It returns no long lists.", "`pagination=...`, and `all_items`"),
            point_id="needs_pagination", setting="pagination",
        )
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
            yield Part(OPEN, text, facts.call(call), "pages of at most 1,000 items and 256 KiB", point_id="needs_page_storage", setting="pagination")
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
        why = "goes in a circle" if any(same_json(cursors[-1], earlier) for earlier in cursors[:-1]) else "does not end"
        yield Part(NOT_MET, f"The list {why}: page {len(cursors)} still gives a cursor.", everything)
    if len(step.calls) < 2:
        yield Part(OPEN, "The list has only one page.", everything, "an example with more than one page", point_id="needs_pagination_example", setting="pagination")
    expected = step.facts.get("expected")
    if expected is None or not Payload.from_dict(expected).has():
        text = "Nothing says what the whole list holds."
        yield Part(OPEN, text, everything, "`all_items`: the whole list, to compare the pages with", point_id="needs_all_items", setting="all_items")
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
