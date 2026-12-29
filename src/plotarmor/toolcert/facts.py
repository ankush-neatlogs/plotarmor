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
from plotarmor.toolcert.plan import Probe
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
    def wrote(self) -> bool | None:
        """None: nobody looked, and the tool did run."""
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
        dynamic = {"probe", "about", "identity", "identity_number", "changed_before", "read_back_problem"}
        if self.probe == Probe.PAGES:
            dynamic.update(("expected", "expected_problem"))
        facts = {name: value for name, value in self.facts.items() if name not in dynamic}
        calls = self.calls[:1] if self.probe == Probe.PAGES else self.calls
        return probe_request(self.probe, self.about, facts, [call.made.arguments for call in calls])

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
        answers = {answer["call_id"]: answer for answer in self.seen["answers"]}
        if len(answers) != len(self.seen["answers"]) or not self.calls or len(self.calls) != len(answers):
            return False
        if self.probe == Probe.PARALLEL and len(self.calls) != 2:
            return False
        for call in self.calls:
            if (call.made.tool, call.made.tool_version) != (tool.name, tool.version):
                return False
            answer = answers.get(call.made.call_id)
            if not answer or (call.ended is None and not answer.get("unfinished") and not call.hung):
                return False
        return True

    def restores(self, first: Step, intervening: Step) -> bool:
        """A shared setting may return to its first value after another call changed it."""
        original = {item["record"]: item.get("after") for item in first.changed or ()}
        between = {item["record"]: item.get("after") for item in intervening.changed or ()}
        return bool(self.changed) and not self.new and all(
            item.get("before") is not None
            and item["before"] == between.get(item["record"])
            and newer(original.get(item["record"]), item.get("after"))
            for item in self.changed or ()
        )


def newer(before: Any, after: Any) -> bool:
    """Both are records, and they differ only in times."""
    if not isinstance(before, dict) or not isinstance(after, dict) or before.keys() != after.keys():
        return False
    return all(is_time(before[k], k) and is_time(after[k], k) for k in before if before[k] != after[k])


def is_time(value: Any, name: str = "") -> bool:
    if isinstance(value, str):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
        return len(value) >= len("2030-01-01T00:00")
    timestamp = name.lower().removesuffix("_ms").endswith(("_at", "timestamp"))
    return timestamp and isinstance(value, (int, float)) and not isinstance(value, bool) and value > 1e9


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
        planned = self.opening.get("planned")
        if not isinstance(planned, dict) or "key_lasts_ms" not in planned:
            return "The record lacks the probe plan."
        if self.stopped or self.left_out:
            return ""  # The checks report what stopped the test and any defects they already saw.
        probes = [s for s in self.steps if s.probe not in (Probe.ODD_KEY, Probe.LATE)]
        if [*(step.probe for step in probes), Probe.LATE] != planned.get("probes"):
            return "The recorded probes do not match the plan."
        if sha256_of([step.request() for step in probes]) != planned.get("requests_sha256"):
            return "The recorded calls do not match the planned requests."
        if self.tool.idempotency is Idempotency.KEY:
            waits = [s.facts.get("wait_ms") for s in self.of(Probe.AGAIN_LATER)]
            expected = [None, planned["key_lasts_ms"]] if planned.get("key_lasts_ms") else [None]
            if waits != expected:
                return "The record lacks the old-key test."
        for step in self.steps:
            if not step.complete(self.tool):
                return f"The record lacks calls or observations for {step.about}."
        identities = {s.facts["identity_number"] for s in self.steps if s.probe != Probe.LATE}
        last = takewhile(lambda s: s.probe == Probe.LATE, reversed(self.steps))
        final = {s.facts["identity_number"] for s in last}
        if final != (identities - {None} or {None}):
            return "The record lacks the final state of the test."
        return ""

    def _note(self, event: Event, note: dict[str, Any]) -> None:
        if "format" in note:
            self.opening = note
        elif "probe" in note:
            self.steps.append(Step(event, note))
        elif "observed" in note and self.steps:
            step = self.steps[-1]
            step.seen_note, step.seen = event, note["observed"]
            for answer in step.seen.get("answers", ()):
                if not {"call_id", "ended", "retry", "problems"} <= answer.keys():
                    step.seen = {}
                    return
                for call in step.calls:
                    if call.made.call_id == answer["call_id"]:
                        call.hung, call.retry = not answer["ended"], answer["retry"]
                        call.problems = tuple(answer["problems"])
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
