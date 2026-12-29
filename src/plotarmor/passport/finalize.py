"""Turns the events of a run into its passport. The same events and results give the same passport.

Each section is one function. It returns what is on record, what is missing and what conflicts. A
section with a conflict is `conflicting`, one with a gap is `missing` and names it, and only then can
it be `recorded` or `none`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from plotarmor.contract import RunResult, Status
from plotarmor.runtime.order import Order
from plotarmor.schema import (
    ActionReceipt,
    ActionState,
    ClaimReceipt,
    ContractError,
    Decision,
    Delegation,
    EffectsRead,
    Event,
    EvidenceRef,
    FaultApplied,
    Message,
    ModelUsage,
    Passport,
    PassportSection,
    Payload,
    PayloadState,
    RecordType,
    RunEnded,
    RunStarted,
    SectionName,
    SectionState,
    ShieldDecision,
    ToolAdded,
    ToolCall,
    ToolDef,
    ToolResult,
    sha256_of,
)


@dataclass(frozen=True, slots=True)
class Receipts:
    """What the other lanes made of the run. None means that nobody made it, which is a gap; an empty
    tuple means that there is nothing. `sampled` False: the sampling rule left out the claims."""

    actions: tuple[ActionReceipt, ...] | None = None
    claims: tuple[ClaimReceipt, ...] | None = None
    sampled: bool = True


def open_passport(started: Event) -> Passport:
    """The passport at the start of a run. It says only that the run exists."""
    if not isinstance(started.body, RunStarted):
        raise ContractError("events", "a passport opens with run_started")
    context = started.body.context
    return Passport(
        context.org_id,
        context.project_id,
        context.run_id,
        context.agent,
        context.plane,
        started.at_ms,
        final=False,
        last_seq=1,
        parent_run_id=context.parent_run_id,
        certificate_id=context.certificate_id,
    )


def finalize(
    events: Iterable[Event],
    run_id: str,
    *,
    result: RunResult | None = None,
    receipts: Receipts | None = None,
    certificate_id: str | None = None,
) -> Passport:
    """The final passport of `run_id`.

    `events` are those of the whole work: the run, the runs that started it and its sub-agents. Those
    of other runs only show that they exist and what was read back. `result` is the referee's, for the
    first run of the work. `certificate_id` is the certificate that was found for the run, if the run
    did not name one. Raises ContractError if there is no start of the run, or if something given is
    about another run.
    """
    work = _Work(events, run_id)
    receipts = receipts or Receipts()
    _check_given(work, result, receipts)
    context = work.start.context
    sections = [
        _accepted(work),
        _tools(work),
        _actions(work, receipts),
        _claims(work, receipts),
        _outcome(work, result),
        _cost(work, result),
        _stability(work, result),
    ]
    return Passport(
        context.org_id,
        context.project_id,
        run_id,
        context.agent,
        context.plane,
        work.mine[0].at_ms,
        final=True,
        sections=tuple(section.build() for section in sections),
        ended_at_ms=work.end.at_ms if work.end else None,
        last_seq=work.mine[-1].seq,
        lost_events=work.lost,
        events_sha256=sha256_of([event.to_dict() for event in work.mine]),
        result_sha256=None if result is None else sha256_of(result.to_dict()),
        parent_run_id=context.parent_run_id,
        child_run_ids=tuple(work.children),
        certificate_id=context.certificate_id or certificate_id,
        verdict=None if result is None else result.verdict,
    )


class _Work:
    """The events of one run, and what the other runs of the work say about it."""

    def __init__(self, events: Iterable[Event], run_id: str) -> None:
        runs: dict[str, dict[int, Event]] = {}
        for event in events:
            mine = runs.setdefault(event.run_id, {})
            if mine.setdefault(event.seq, event) != event:
                raise ContractError("events", f"{event.run_id} has two events {event.seq}")
        if 1 not in runs.get(run_id, {}):
            raise ContractError("events", f"do not have the start of {run_id}")
        self.runs = {name: [found[seq] for seq in sorted(found)] for name, found in runs.items()}
        self.order = Order(event for found in self.runs.values() for event in found)
        self.unknown_tools: set[str] = set()
        self.run_id = run_id
        self.mine = self.runs[run_id]
        first = self.mine[0]
        assert isinstance(first.body, RunStarted)
        self.start = first.body
        scope = (first.org_id, first.project_id)
        if any((e.org_id, e.project_id) != scope for found in self.runs.values() for e in found):
            raise ContractError("events", "are from more than one project")
        self.ends = [event for event in self.mine if isinstance(event.body, RunEnded)]
        self.end = self.ends[0] if self.ends else None
        self.lost = _lost(self.mine)
        added = [event.body.tool for event in self.mine if isinstance(event.body, ToolAdded)]
        self.tools: dict[str, ToolDef] = {}
        self.ambiguous: set[str] = set()  # with two definitions, nobody knows which one a call used
        for tool in (*self.start.tools, *added):
            if self.tools.setdefault(tool.name, tool) != tool:
                self.ambiguous.add(tool.name)
        self.calls = [(e, e.body) for e in self.mine if isinstance(e.body, ToolCall)]
        self.all_calls = {
            e.body.call_id for found in self.runs.values() for e in found if isinstance(e.body, ToolCall)
        }
        self.results = {e.body.call_id: (e, e.body) for e in self.mine if isinstance(e.body, ToolResult)}
        self.named = [e.body.child_run_id for e in self.mine if isinstance(e.body, Delegation)]
        came = [name for name in self.runs if self._parent(name) == run_id]
        self.children = list(dict.fromkeys([*self.named, *sorted(came)]))

    def _parent(self, run_id: str) -> str | None:
        body = self.runs[run_id][0].body
        return body.context.parent_run_id if isinstance(body, RunStarted) else None

    def gaps(self, what: str) -> list[str]:
        """Why a list of `what` may be incomplete."""
        out = []
        if self.lost:
            out.append(f"{self.lost} lost events, which may hold {what}")
        if self.end is None:
            out.append(f"the end of the run, before which there may be more {what}")
        for child in self.children:
            events = self.runs.get(child)
            if events is None or events[0].seq != 1:
                out.append(f"the record of sub-agent run {child}")
            elif _lost(events) or not any(isinstance(event.body, RunEnded) for event in events):
                out.append(f"the full record of sub-agent run {child}")
            elif child not in self.named:
                out.append(f"the event that started sub-agent run {child}")
        return out


def _lost(events: Sequence[Event]) -> int:
    """Events that the recorder counted as lost, and numbers that are not there."""
    counted = max((e.body.lost_events for e in events if isinstance(e.body, RunEnded)), default=0)
    return counted + events[-1].seq - len(events)


def _check_given(work: _Work, result: RunResult | None, receipts: Receipts) -> None:
    context = work.start.context
    scope = (context.org_id, context.project_id)
    if result is not None:
        agent = (result.agent.name, result.agent.version)
        same = (result.scope.org_id, result.scope.project_id) == scope and result.run_id == work.run_id
        if not same or agent != (context.agent.name, context.agent.version):
            raise ContractError("result", "is about another run or agent version")
    for action in receipts.actions or ():
        if (action.action.org_id, action.action.project_id, action.run_id) != (*scope, work.run_id):
            raise ContractError("receipts.actions", f"{action.receipt_id} is about another run")
    for claim in receipts.claims or ():
        if (claim.org_id, claim.project_id, claim.run_id) != (*scope, work.run_id):
            raise ContractError("receipts.claims", f"{claim.receipt_id} is about another run")
    for items in (receipts.actions, receipts.claims):
        ids = [item.receipt_id for item in items or ()]
        if len(set(ids)) != len(ids):
            raise ContractError("receipts", "repeat a receipt")


# --- Sections ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Section:
    name: SectionName
    count: int = 0
    evidence: list[EvidenceRef] = field(default_factory=list)
    receipt_ids: tuple[str, ...] = ()
    missing: list[str] = field(default_factory=list)
    conflicts: bool = False
    not_sampled: bool = False

    def cite(self, event: Event, path: str) -> None:
        record = event.to_dict()
        self.evidence.append(EvidenceRef.to(event.run_id, RecordType.EVENT, str(event.seq), record, path))

    def cite_result(self, result: RunResult, path: str) -> None:
        kind, run_id = RecordType.RUN_RESULT, result.run_id
        self.evidence.append(EvidenceRef.to(run_id, kind, run_id, result.to_dict(), path))

    def build(self) -> PassportSection:
        state = SectionState.RECORDED if self.count else SectionState.NONE
        if self.conflicts and self.evidence:
            state, self.missing = SectionState.CONFLICTING, []
        elif self.missing:
            state = SectionState.MISSING
        elif self.not_sampled:
            state = SectionState.NOT_SAMPLED
        evidence, missing = tuple(dict.fromkeys(self.evidence)), tuple(dict.fromkeys(self.missing))
        return PassportSection(self.name, state, self.count, evidence, self.receipt_ids, missing)


def _accepted(work: _Work) -> _Section:
    out = _Section(SectionName.ACCEPTED)
    requests = work.start.context.requests
    if requests is None:
        out.missing.append("what was asked for, from a source outside the agent")
    else:
        out.count = len(requests)
        out.cite(work.mine[0], "body.context.requests")
    return out


def _tools(work: _Work) -> _Section:
    out = _Section(SectionName.TOOLS, count=len(work.calls))
    made = {call.call_id for _, call in work.calls}
    out.conflicts = len(made) != len(work.calls)
    for event, call in work.calls:
        out.cite(event, "body")
        if call.tool not in work.tools:
            out.missing.append(f"the definition of {call.tool}")
        if call.tool in work.ambiguous:
            out.missing.append(f"which of two definitions of {call.tool} was used")
        out.missing += _cut(call.arguments, f"the arguments of {call.call_id}")
        if call.call_id not in work.results:
            out.missing.append(f"the end of {call.call_id}")
    for call_id, (event, result) in work.results.items():
        out.cite(event, "body")
        if call_id not in made:
            out.missing.append(f"the start of {call_id}")
        if result.result is not None:
            out.missing += _cut(result.result, f"the result of {call_id}")
    for event in work.mine:
        about = getattr(event.body, "call_id", None)
        if isinstance(event.body, (ShieldDecision, FaultApplied)) and about not in made:
            out.missing.append(f"the start of {about}")
    out.missing += work.gaps("tool calls")
    if not work.calls and work.end:
        out.cite(work.end, "body.lost_events")
    return out


def _cut(payload: Payload, what: str) -> list[str]:
    """What was not stored although nobody asked for that. A redacted value is on record as redacted,
    and one that is too large still has its hash."""
    if payload.state is PayloadState.NOT_JSON:
        return [f"{what}, which has no JSON form"]
    if payload.state in (PayloadState.PARTIAL, PayloadState.CLIPPED):
        return [f"parts of {what}: {', '.join(payload.removed[:5]) or 'nobody knows which'}"]
    return []


def _actions(work: _Work, receipts: Receipts) -> _Section:
    out = _Section(SectionName.ACTIONS)
    made = {call.call_id: call for _, call in work.calls}
    writes = {call.tool for call in made.values() if call.tool not in work.tools or work.tools[call.tool].writes}
    readings = _readings(work)
    effect_ids: set[str] = set()
    for tool in sorted(writes | readings.keys()):
        if tool not in readings:
            if tool in work.unknown_tools:
                out.missing.append(f"the order of the calls to {tool} and its reading is not recorded")
            else:
                out.missing.append(f"the effects of {tool}, read back from the target system")
            continue
        event, body = readings[tool]
        found = [effect for effect in body.effects if effect.tool == tool]
        effect_ids |= {effect.id for effect in found}
        if tool in writes:
            out.cite(event, "body.effects")
        for effect in found:
            if effect.call_id in made:
                out.count += 1
                if tool not in writes:  # it was declared as a read
                    out.cite(event, "body.effects")
                    out.conflicts = True
            elif effect.call_id not in work.all_calls and event.run_id == work.run_id:
                out.count += 1
                out.missing.append(f"the call that wrote {effect.id}")
    for call_id, (event, result) in work.results.items():
        call = made.get(call_id)
        unseen = result.effect_id is not None and result.effect_id not in effect_ids
        if call and call.tool in writes and call.tool in readings and unseen:
            out.cite(event, "body.effect_id")  # the tool names a write that is not there
            out.conflicts = True
    _action_receipts(work, receipts, out, effect_ids, readings)
    out.missing += work.gaps("writes")
    if not writes and not out.evidence and work.end:
        out.cite(work.end, "body.lost_events")
    return out


def _readings(work: _Work) -> dict[str, tuple[Event, EffectsRead]]:
    """The last reading of each tool, if it is later than the last call to that tool for certain. The first run
    of the work reads for all of its sub-agents."""
    out: dict[str, tuple[Event, EffectsRead]] = {}
    own_calls = {call.call_id for _, call in work.calls}
    for events in work.runs.values():
        for event in events:
            if not isinstance(event.body, EffectsRead):
                continue
            for tool in event.body.tools:
                if not work.order.valid_reading(event):
                    work.unknown_tools.add(tool)
                    continue
                before = out.get(tool)
                if before is None:
                    out[tool] = (event, event.body)
                else:
                    relation = work.order.relation(before[0], event)
                    if relation is True:
                        out[tool] = (event, event.body)
                    elif relation is None:
                        if any(effect.call_id in own_calls for effect in event.body.effects):
                            out[tool] = (event, event.body)
                        else:
                            work.unknown_tools.add(tool)
                            del out[tool]
    for event, call in work.calls:
        reading = out.get(call.tool)
        if reading is None:
            continue
        relation = work.order.relation(event, reading[0])
        if relation is True:
            continue
        if relation is None:
            if any(effect.call_id == call.call_id for effect in reading[1].effects):
                continue
            work.unknown_tools.add(call.tool)
        del out[call.tool]
    return out


def _action_receipts(
    work: _Work,
    receipts: Receipts,
    out: _Section,
    effect_ids: set[str],
    readings: Mapping[str, object],
) -> None:
    given = receipts.actions or ()
    out.receipt_ids = tuple(item.receipt_id for item in given)
    covered = {(item.action.key, item.slot) for item in given}
    for event in work.mine:
        body = event.body
        if not isinstance(body, ShieldDecision):
            continue
        out.cite(event, "body")
        if body.decision is Decision.RUN and (body.action_key, body.slot) not in covered:
            out.missing.append(f"the receipt of the write that {body.call_id} made")
    for item in given:
        if item.state in (ActionState.CLAIMED, ActionState.UNCERTAIN):
            out.missing.append(f"whether the write of {item.receipt_id} happened")
        read = item.action.tool in readings
        if item.state is ActionState.DONE and read and item.effect_id not in {None, *effect_ids}:
            out.conflicts = True  # the receipt says that it was written, and the target system does not


def _claims(work: _Work, receipts: Receipts) -> _Section:
    out = _Section(SectionName.CLAIMS)
    finals = [(e, e.body) for e in work.mine if isinstance(e.body, Message) and e.body.final]
    if not finals:
        if work.start.context.parent_run_id is not None and work.end and not work.lost:
            out.cite(work.mine[0], "body.context.parent_run_id")  # its answer goes to the parent
        else:
            out.missing.append("the final message")
        return out
    event, message = finals[-1]  # the user has the last one
    out.cite(event, "body.content")
    if not receipts.sampled:
        if receipts.claims:
            raise ContractError("receipts.claims", "are for a sampled run only")
        out.not_sampled = True
        return out
    if not message.content.has():
        out.missing.append(f"the whole final message, which was stored as {message.content.state}")
        return out
    if receipts.claims is None:
        out.missing.append("the receipts of the claims in the final message")
        return out
    text = message.content.value
    for item in receipts.claims:
        quote = item.quote
        there = isinstance(text, str) and text[quote.start : quote.end] == quote.text
        if item.message_id != message.message_id or not there:
            out.conflicts = True
    out.count = len(receipts.claims)
    out.receipt_ids = tuple(item.receipt_id for item in receipts.claims)
    return out


def _outcome(work: _Work, result: RunResult | None) -> _Section:
    out = _Section(SectionName.OUTCOME)
    if work.end is None:
        out.missing.append("the end of the run")
    else:
        out.count = 1
        out.cite(work.end, "body.outcome")
        # Usage and effects may come after the end. A new call or another end may not.
        late = [event for event, _ in work.calls if event.seq > work.end.seq] + work.ends[1:]
        for event in late:
            out.cite(event, "body.kind")
        out.conflicts = bool(late)
    if result is None:
        if work.start.context.parent_run_id is None:  # the first run answers for its sub-agents
            out.missing.append("the referee's result, which says whether the run did what was asked")
        return out
    for i, finding in enumerate(result.findings):
        if finding.check == "outcome.requested_effects":
            out.cite_result(result, f"findings.{i}.status")
            out.conflicts |= finding.status is Status.INCONCLUSIVE
            if finding.status is Status.NOT_ASSESSED:
                out.missing += finding.missing
    return out


def _cost(work: _Work, result: RunResult | None) -> _Section:
    out = _Section(SectionName.COST)
    for event in work.mine:
        if isinstance(event.body, ModelUsage):
            usage = event.body
            out.count += 1
            out.cite(event, "body")
            if usage.cost_microusd is None and None in (usage.input_tokens, usage.output_tokens):
                out.missing.append(f"the tokens of model turn {usage.usage_id}")
    if not out.count:
        out.missing.append("the usage of the model")
    if result is not None:
        out.cite_result(result, "economics")
        if result.economics.total_microusd is None:
            out.missing.append("the cost in dollars, because a part of it has no known price")
    elif work.start.context.parent_run_id is None:
        out.missing.append("the referee's result, which has the cost of the run")
    out.missing += work.gaps("model turns")
    return out


def _stability(work: _Work, result: RunResult | None) -> _Section:
    """One run has no variance. This says whether the values that repeats are compared on are there."""
    out = _Section(SectionName.STABILITY)
    out.missing += work.gaps("steps")
    if work.end is not None:
        out.count = 1
        out.cite(work.end, "body.outcome")
    if result is not None:
        out.cite_result(result, "verdict")
    elif work.start.context.parent_run_id is None:
        out.missing.append("the referee's result")
    open_calls = [c.call_id for _, c in work.calls if work.results.get(c.call_id) is None]
    out.missing += [f"the end of {call_id}" for call_id in open_calls]
    return out
