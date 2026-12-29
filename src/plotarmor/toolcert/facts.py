"""The events of one test, read back step by step. Nothing is judged here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import takewhile
from typing import Any

from plotarmor.contract import ContractError, Effect
from plotarmor.schema import (
    EffectsBefore,
    EffectsRead,
    Event,
    EvidenceRef,
    Idempotency,
    Message,
    PayloadState,
    RecordType,
    ResultStatus,
    Role,
    RunContext,
    RunEnded,
    RunOutcome,
    RunStarted,
    ToolCall,
    ToolDef,
    ToolResult,
    sha256_of,
)
from plotarmor.toolcert.plan import Probe, same_json
from plotarmor.toolcert.probes import NOTE, new, probe_request

Evidence = tuple[EvidenceRef, ...]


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
    def uncertain(self) -> bool:
        return any(item.get("problem") for item in self.changed or ())

    @property
    def wrote(self) -> bool | None:
        """None: nobody looked, or state data was not stored whole."""
        if self.uncertain:
            return None
        if self.new or self.changed:
            return True
        unseen = self.new is None and self.changed is None
        return None if unseen and self.seen.get("ran", True) else False

    @property
    def wrote_again(self) -> bool | None:
        """The same for a repeat. A record that only got a newer time, such as `updated_at`, is no second
        effect. A number that grows is one."""
        if not self.wrote:
            return self.wrote
        old = {effect.id: effect.fields for effect in listed(self.before)}
        listing = all(effect.id in old and newer(old[effect.id], effect.fields) for effect in self.new or ())
        return not (listing and all(newer(i.get("before"), i.get("after")) for i in self.changed or ()))

    def request(self) -> dict[str, Any]:
        dynamic = {"changed_before", "read_back_problem"}
        if self.probe == Probe.PAGES:
            dynamic.update(("expected", "expected_problem"))
        facts = {name: value for name, value in self.facts.items() if name not in dynamic}
        calls = self.calls[:1] if self.probe == Probe.PAGES else self.calls
        return probe_request(facts, [call.made.arguments for call in calls])

    def covers(self, stop: int, calls_before: int) -> bool:
        """No event can be discarded or assigned to another step. Parallel calls may interleave."""
        call_ids = {f"call-{calls_before + i + 1}" for i in range(len(self.calls))}
        if {c.made.call_id for c in self.calls} != call_ids:
            return False
        calls = sorted(event.seq for call in self.calls for event in (call.started, call.ended) if event)
        before = [self.before.seq] if self.before else []
        after = [event.seq for event in (self.after, self.seen_note) if event]
        return [*before, *calls, *after] == list(range(self.note.seq + 1, stop))

    def _pages_match(self, tool: ToolDef) -> bool:
        paging = tool.pagination
        listing = self.calls[0].made.arguments.value
        if paging is None or not isinstance(listing, dict):
            return False
        for previous, call in zip(self.calls, self.calls[1:], strict=False):
            result = previous.result.result if previous.result else None
            if not result or not isinstance(result.value, dict):
                return False
            cursor = result.value.get(paging.next_cursor_field)
            expected = {**listing, paging.cursor_argument: cursor}
            if cursor in (None, "") or not same_json(call.made.arguments.value, expected):
                return False
        return True

    def observe(self, event: Event, observed: Any) -> None:
        self.seen_note = event
        if not isinstance(observed, dict) or not isinstance(observed.get("answers"), list):
            return
        calls = {call.made.call_id: call for call in self.calls}
        for answer in observed["answers"]:
            if (
                not isinstance(answer, dict)
                or not isinstance(answer.get("call_id"), str)
                or not isinstance(answer.get("ended"), bool)
                or not isinstance(answer.get("unfinished"), bool)
                or not isinstance(answer.get("problems"), list)
                or not all(isinstance(item, str) for item in answer["problems"])
                or "retry" not in answer
            ):
                return
            call = calls.pop(answer["call_id"], None)
            if call is None or (call.ended is None) != (not answer["ended"] or answer["unfinished"]):
                return
            call.hung, call.retry = not answer["ended"], answer["retry"]
            call.problems = tuple(answer["problems"])
        if not calls:
            self.seen = observed

    def complete(self, tool: ToolDef) -> bool:
        if not {"identity", "identity_number", "changed_before", "read_back_problem"} <= self.facts.keys():
            return False
        has_identity = self.facts["identity_number"] is not None or self.probe == Probe.OTHER_IDENTITY
        lookup = tool.read_back is not None and has_identity
        if lookup and self.before is None and not self.facts["read_back_problem"]:
            return False
        for event in (self.before, self.after):
            if event and isinstance(event.body, (EffectsBefore, EffectsRead)) and event.body.tools != (tool.name,):
                return False
        if self.probe in (Probe.OTHER_IDENTITY, Probe.LATE):
            return not self.calls and self.after is None and self.seen_note is None
        if not {"answers", "changed", "ran", "found", "read_back_problem"} <= self.seen.keys():
            return False
        if lookup and self.after is None and not self.seen["read_back_problem"]:
            return False
        if not self.calls or (self.probe == Probe.PARALLEL and len(self.calls) != 2):
            return False
        if any((call.made.tool, call.made.tool_version) != (tool.name, tool.version) for call in self.calls):
            return False
        return self.probe != Probe.PAGES or self._pages_match(tool)

    def restores(self, first: Step, intervening: Step) -> bool:
        """A shared setting may return to its first value after another call changed it."""
        original = {item["record"]: item.get("after") for item in first.changed or ()}
        between = {item["record"]: item.get("after") for item in intervening.changed or ()}
        return bool(self.changed) and not self.new and all(
            item.get("before") is not None
            and same_json(item["before"], between.get(item["record"]))
            and newer(original.get(item["record"]), item.get("after"))
            for item in self.changed or ()
        )


def newer(before: Any, after: Any) -> bool:
    """Both are records, and they differ only in times."""
    if not isinstance(before, dict) or not isinstance(after, dict) or before.keys() != after.keys():
        return False
    return all(is_time(before[k], k) and is_time(after[k], k) for k in before if not same_json(before[k], after[k]))


def is_time(value: Any, name: str = "") -> bool:
    timestamp = name.lower()
    bookkeeping = timestamp in {"changed_at", "updated_at", "last_changed_at", "last_updated_at", "timestamp"}
    if not bookkeeping:
        return False
    if isinstance(value, str):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
        return len(value) >= len("2030-01-01T00:00")
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 1e9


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
        self.events_before: int | None = None
        self.evidence_sha256: str | None = None
        self.stopped: Event | None = None
        self._cache: dict[int, dict[str, Any]] = {}
        calls: dict[str, Call] = {}
        scope = self.context.org_id, self.context.project_id, self.context.run_id
        for event in self.events[1:]:
            if (event.org_id, event.project_id, event.run_id) != scope:
                raise ContractError("events", "include another run")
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
            elif isinstance(body, RunEnded) and body.outcome is not RunOutcome.COMPLETED:
                self.stopped = event
        if self.opening.get("format") not in (NOTE, "plotarmor.toolcert-events/v1"):
            raise ContractError("events", "are not those of a ToolCert test")
        self.gap = self._gap()

    def _gap(self) -> str:
        """Check the record before a partial step can be mistaken for a complete one."""
        if self.opening["format"] != NOTE:
            return "This older record cannot prove which probes ran. Run ToolCert again."
        end = self.events[-1].body
        if not isinstance(end, RunEnded) or self.events_before != len(self.events) - 2:
            return "The record lacks events or the end of the test."
        if end.lost_events or any(event.seq != i for i, event in enumerate(self.events, 1)):
            return "The record lacks events."
        if self.evidence_sha256 != sha256_of([event.to_dict() for event in self.events[:-2]]):
            return "The record lacks the original probe evidence. Run ToolCert again."
        if self.context.agent.config_sha256 != sha256_of([self.tool.digest(), self.opening]):
            return "The record lacks the original probe plan. Run ToolCert again."
        planned = self.opening.get("planned")
        required = {"calls", "effects", "max_effects", "probes", "requests", "requests_sha256", "key_lasts_ms"}
        if not isinstance(planned, dict) or not required <= planned.keys():
            return "The record lacks the probe plan."
        if any(
            type(planned[name]) is not int or planned[name] < 0
            for name in ("calls", "effects", "max_effects")
        ):
            return "The record has an invalid probe plan."
        if not isinstance(planned["probes"], list) or not isinstance(planned["requests"], list):
            return "The record has an invalid probe plan."
        if self.stopped:
            return ""  # The checks report what stopped the test and any defects they already saw.
        if self.left_out:
            skipped = [[probe] for probe in Probe]
            if any(note["left_out"] not in skipped for _, note in self.left_out):
                return "The record does not say which probe was skipped."
            return ""  # Each skipped probe keeps its check open.
        probes = [s for s in self.steps if s.probe not in (Probe.ODD_KEY, Probe.LATE)]
        if [step.probe for step in probes] + [Probe.LATE] != planned.get("probes"):
            return "The recorded probes do not match the plan."
        requests = [step.request() for step in probes]
        if planned["calls"] != sum(len(request["calls"]) for request in requests):
            return "The recorded calls do not match the planned count."
        if planned.get("requests") != requests or sha256_of(requests) != planned.get("requests_sha256"):
            return "The recorded calls do not match the planned requests."
        if self.tool.idempotency is Idempotency.KEY:
            waits = [s.facts.get("wait_ms") for s in self.of(Probe.AGAIN_LATER)]
            expected = [None, planned["key_lasts_ms"]] if planned.get("key_lasts_ms") else [None]
            if not same_json(waits, expected):
                return "The record lacks the old-key test."
        if not self.steps or self.steps[0].note.seq != 3:
            return "The record lacks the start of the test."
        calls_before = 0
        for index, step in enumerate(self.steps):
            stop = self.steps[index + 1].note.seq if index + 1 < len(self.steps) else len(self.events) - 1
            if not step.covers(stop, calls_before) or not step.complete(self.tool):
                return f"The record lacks calls or observations for {step.about}."
            calls_before += len(step.calls)
            if step.probe == Probe.ODD_KEY and not self._repeats_wrong_key(index):
                return "The record does not repeat the accepted key."
        identities = {
            step.facts["identity_number"]: step.facts["identity"] for step in probes
            if step.facts["identity_number"] is not None
        }
        last = takewhile(lambda s: s.probe == Probe.LATE, reversed(self.steps))
        final = [(s.facts["identity_number"], s.facts["identity"]) for s in last]
        if not same_json(final[::-1], list(identities.items()) or [(None, None)]):
            return "The record lacks the final state of the test."
        return ""

    def _repeats_wrong_key(self, index: int) -> bool:
        if not index:
            return False
        previous = self.steps[index - 1]
        if previous.probe != Probe.INVALID or previous.facts["field"] != self.tool.key_argument:
            return False
        expected = {**previous.request(), "probe": Probe.ODD_KEY, "about": f"{previous.about}, sent again"}
        return previous.calls[0].ok and same_json(expected, self.steps[index].request())

    def _note(self, event: Event, note: dict[str, Any]) -> None:
        if "format" in note:
            self.opening = note
        elif "probe" in note:
            self.steps.append(Step(event, note))
        elif "observed" in note and self.steps:
            self.steps[-1].observe(event, note["observed"])
        elif "left_out" in note:
            self.left_out.append((event, note))
        elif "left_behind" in note:
            self.left_behind, self.effects = note["left_behind"], note["effects"]
            self.events_before = note.get("events_before")
            self.evidence_sha256 = note.get("evidence_sha256")

    def of(self, *probes: Probe) -> list[Step]:
        return [step for step in self.steps if step.probe in probes]

    def one(self, probe: Probe) -> Step | None:
        """The step of this kind, if its calls were made."""
        return next((step for step in self.of(probe) if step.calls), None)

    def answer_gaps(self) -> tuple[str, ...]:
        gaps: list[str] = []
        for step in self.steps:
            for call in step.calls:
                stored = call.result.result if call.result else None
                if stored is None or stored.state in (PayloadState.COMPLETE, PayloadState.REDACTED):
                    continue
                fields = ", ".join(stored.removed) if stored.removed else "the answer"
                gaps.append(f"{step.about}: {fields} is not stored whole")
        return tuple(dict.fromkeys(gaps))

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


def is_valid(step: Step) -> bool:
    """The calls of the step fit the input schema, or their owner says that they work."""
    return step.probe not in (Probe.INVALID, Probe.ODD_KEY, Probe.FAILURE, Probe.AUTH, Probe.CURSOR, Probe.RATE_LIMITED)
