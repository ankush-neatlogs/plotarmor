"""The events of one test, read back step by step. Nothing is judged here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from plotarmor.contract import ContractError, Effect
from plotarmor.schema import (
    EffectsBefore,
    EffectsRead,
    Event,
    EvidenceRef,
    Message,
    RecordType,
    ResultStatus,
    Role,
    RunContext,
    RunEnded,
    RunStarted,
    ToolCall,
    ToolDef,
    ToolResult,
)
from plotarmor.toolcert.plan import Probe
from plotarmor.toolcert.probes import NOTE, new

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


def is_valid(step: Step) -> bool:
    """The calls of the step fit the input schema, or their owner says that they work."""
    return step.probe not in (Probe.INVALID, Probe.ODD_KEY, Probe.FAILURE, Probe.AUTH, Probe.CURSOR, Probe.RATE_LIMITED)
