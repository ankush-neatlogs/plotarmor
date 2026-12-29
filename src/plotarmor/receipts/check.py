"""Turns the final message of a recorded run into receipts.

The labels come from the referee, `check_run`. This module gives it the claims, so nobody has to
trust the recorder to list them all, and ties its evidence to the stored events.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor import __version__
from plotarmor.contract import (
    Claim,
    ContractError,
    Effect,
    Evidence,
    Label,
    Receipt,
    Run,
    RunResult,
    Source,
    Status,
)
from plotarmor.engine import check_run
from plotarmor.interfaces import Judge
from plotarmor.judge import Budget
from plotarmor.receipts.judged import JudgeRecord, JudgeState, ask_judge
from plotarmor.receipts.reading import DENIED, Part, Reading, read_message
from plotarmor.receipts.readings import Clash, find_clashes
from plotarmor.receipts.records import READER, is_open, read_by_records
from plotarmor.receipts.rules import ClaimRule
from plotarmor.schema import (
    Check,
    ClaimReceipt,
    EffectsRead,
    Event,
    EvidenceRef,
    Message,
    PayloadState,
    Quote,
    RecordType,
    RunStarted,
    ToolAdded,
    ToolCall,
    ToolResult,
    sha256_of,
)

CHECK = "receipts.final_claims"


@dataclass(frozen=True, slots=True)
class MessageCheck:
    """`run` holds the claims that were read, and `result` is what the referee says about it. Its
    effects differ from the ones that were passed in only for records that two readings disagree about.

    `reading` is None when no final message is on record. `check` is the finding of the referee, with
    evidence that points into the stored events.
    """

    run: Run
    result: RunResult
    reading: Reading | None
    judge: JudgeRecord
    receipts: tuple[ClaimReceipt, ...]
    check: Check


def check_message(
    run: Run,
    events: Iterable[Event],
    rules: Sequence[ClaimRule],
    judge: Judge | None = None,
    budget: Budget = Budget(),  # noqa: B008 - it is frozen
    *,
    records: bool = True,
) -> MessageCheck:
    """`run` is `to_run(events)`. Claims and unclassified text that it already holds are replaced.

    A type is required if `run.policy` declares it or its rule says high risk, and so is a statement
    beside it that such a thing did not happen. Unless `records` is False, the record reader tries the
    statements that the rules of the owner leave open. What it cannot read either, a judge may.
    A record that was read back twice with different values settles nothing.
    """
    events = list(events)
    run, clashes = find_clashes(run, events)
    log = _Log(run, events, clashes)
    run = replace(run, policy=replace(run.policy, declared_claim_types=_required(run, rules)))
    if log.message_id is None or run.final_message is None:
        run = replace(run, final_message=None, claims=None, unclassified_text=())
        result = check_run(run)
        return MessageCheck(run, result, None, JudgeRecord(JudgeState.NOT_NEEDED), (), _check(result, (), log))
    reading = read_message(run.final_message, rules)
    if records and reading.unclassified:
        reading = read_by_records(reading, run, rules, log.complete_tools(), log.disputed, name_open=judge is None)
    reading, asked = ask_judge(reading, rules, judge, budget)
    run = with_claims(run, reading)
    result = check_run(run)
    read_by = {claim.id: part for part in reading.parts for claim in part.claims}
    claims = {claim.id: claim for claim in run.claims or ()}
    receipts = tuple(log.receipt(claims[r.claim_id], r, read_by[r.claim_id]) for r in result.receipts)
    return MessageCheck(run, result, reading, asked, receipts, _check(result, receipts, log))


def with_claims(run: Run, reading: Reading) -> Run:
    """The run with what was read in its message, for `check_run`."""
    if run.final_message != reading.message:
        raise ContractError("reading.message", "is not the final message of the run")
    declared = run.policy.declared_claim_types
    said = dict.fromkeys(claim.type for claim in reading.claims)
    # "I could not refund it" speaks of a refund as much as "I refunded it" does. A message that says
    # only this makes no claim that a refund was made, so what the policy asks for is still missing.
    if any(kind in declared for kind in said):
        denials = [f"{kind}{DENIED}" for kind in declared if f"{kind}{DENIED}" in said]
        declared = tuple(dict.fromkeys((*declared, *denials)))
        run = replace(run, policy=replace(run.policy, declared_claim_types=declared))
    texts = tuple(part.quote.text for part in reading.parts if is_open(part))
    return Run.from_dict(replace(run, claims=reading.claims, unclassified_text=texts).to_dict())


def _required(run: Run, rules: Sequence[ClaimRule]) -> tuple[str, ...]:
    risky = (rule.claim.type for rule in rules if rule.high_risk)
    return tuple(dict.fromkeys((*run.policy.declared_claim_types, *risky)))


# --- Evidence ----------------------------------------------------------------------------------------


class _Log:
    """The stored events, with the places that the referee's evidence means."""

    def __init__(self, run: Run, events: Iterable[Event], clashes: Mapping[str, Clash]) -> None:
        self._run, self._clashes = run, clashes
        self._events: dict[tuple[str, int], tuple[Event, dict[str, Any]]] = {}
        self._effects: dict[str, tuple[Event, int]] = {}
        self.disputed: list[Effect] = []
        self._reads: dict[str, Event] = {}  # for each tool, the last event that read it back
        self._calls: dict[str, Event] = {}
        self._results: dict[str, Event] = {}
        self._tools: dict[str, tuple[Event, str]] = {}  # with the path of the definition
        self.in_doubt: set[str] = set()  # the claims that rest on a clash
        self._message: Event | None = None
        self.message_id: str | None = None  # None if there is no whole final message
        known = {effect.id: effect for effect in run.effects or ()}
        for event in events:
            body = event.body
            if (event.org_id, event.project_id) != (run.scope.org_id, run.scope.project_id):
                raise ContractError("events", "belong to another organization or project than the run")
            own = event.run_id == run.run_id
            if isinstance(body, EffectsRead) and own:
                self._reads |= dict.fromkeys(body.tools, event)
                for i, effect in enumerate(body.effects):
                    if effect.id in clashes and clashes[effect.id].tool == effect.tool:
                        self.disputed.append(effect)
                    same = known.get(effect.id)
                    if same is not None and same.tool == effect.tool and _holds(effect.fields, same.fields):
                        self._effects[effect.id] = (event, i)
            elif isinstance(body, ToolCall):
                self._calls[body.call_id] = event
            elif isinstance(body, ToolResult):
                self._results[body.call_id] = event
            elif isinstance(body, RunStarted) and own:
                self._tools |= {tool.name: (event, f"body.tools.{i}") for i, tool in enumerate(body.tools)}
            elif isinstance(body, ToolAdded) and own:
                self._tools[body.tool.name] = (event, "body.tool")
            elif isinstance(body, Message) and own and body.final:
                # What the run holds must be what was recorded, and all of it.
                whole = body.content.state is PayloadState.COMPLETE and body.content.value == run.final_message
                self._message, self.message_id = (event, body.message_id) if whole else (None, None)

    def complete_tools(self) -> set[str]:
        """Uniqueness and counts need all effects of this tool, not just one record that fits."""
        expected: dict[str, set[str]] = {}
        for effect in self._run.effects or ():
            expected.setdefault(effect.tool, set()).add(effect.id)
        disputed: dict[str, set[str]] = {}
        for record in self.disputed:
            disputed.setdefault(record.tool, set()).add(record.id)
        complete = set()
        for tool, event in self._reads.items():
            body = event.body
            if isinstance(body, EffectsRead):
                stored = {e.id for e in body.effects if e.tool == tool}
                stable = stored - disputed.get(tool, set())
                if stable == expected.get(tool, set()) - disputed.get(tool, set()) and stable <= self._effects.keys():
                    complete.add(tool)
        return complete

    def _ref(self, event: Event | None, path: str, quote: Quote | None = None) -> EvidenceRef | None:
        if event is None:
            return None
        key = (event.run_id, event.seq)
        if key not in self._events:
            self._events[key] = (event, event.to_dict())
        try:
            return EvidenceRef.to(event.run_id, RecordType.EVENT, str(event.seq), self._events[key][1], path, quote)
        except ContractError:
            return None  # it was not stored, or its name cannot be written as a path

    def quoted(self, quote: Quote | None = None) -> EvidenceRef | None:
        return self._ref(self._message, "body.content.value", quote)

    def find(self, item: Evidence, tool: str | None) -> EvidenceRef | None:
        """The place in the events that the referee's evidence came from. None for a value that no
        event holds, such as a claim or the policy."""
        if item.source is Source.EFFECTS and item.id in self._effects:
            event, i = self._effects[item.id]
            return self._ref(event, f"body.effects.{i}.{item.path}")
        if item.source is Source.RUN and item.path == "effects" and self._run.effects == ():
            return self._ref(self._reads.get(tool or ""), "body.effects")
        if item.source is Source.CALLS and item.id is not None:
            head, _, rest = item.path.partition(".")
            if head == "arguments":
                path = f"body.arguments.value.{rest}" if rest else "body.arguments.value"
                return self._ref(self._calls.get(item.id), path)
            return self._ref(self._results.get(item.id), "body.status")
        if item.source is Source.TOOLS and item.id in self._tools:
            event, path = self._tools[item.id]
            return self._ref(event, f"{path}.{item.path}")
        return None

    def _clash(self, claim: Claim, receipt: Receipt) -> Clash | None:
        """The clash that the referee came upon when it looked for the record of the claim."""
        cited = {(item.source, item.id) for item in receipt.evidence}
        for id, clash in self._clashes.items():
            calls = {(Source.CALLS, call_id) for call_id in clash.call_ids}
            if clash.tool == claim.tool and cited & (calls | {(Source.EFFECTS, id)}):
                return clash
        return None

    def receipt(self, claim: Claim, receipt: Receipt, part: Part) -> ClaimReceipt:
        quote, read_by = part.quote, part.read_by
        found = [self.find(item, claim.tool) for item in receipt.evidence]
        if read_by == READER and claim.tool is not None:
            # Even with records of other tools, a count or an absence rests on this tool's read.
            if claim.count is not None or not any(e.tool == claim.tool for e in self._run.effects or ()):
                event = self._reads.get(claim.tool)
                found = [self._ref(event, "body.tools"), self._ref(event, "body.effects")]
        clash = self._clash(claim, receipt) if receipt.label is Label.UNPROVEN else None
        if clash is not None:
            self.in_doubt.add(claim.id)
            found = [self._ref(event, path) for event, path in clash.places] + found
        records = list(dict.fromkeys(_key(ref) for ref in found if ref is not None))
        by_key = {_key(ref): ref for ref in found if ref is not None}
        label, reason = receipt.label, clash.text if clash is not None else receipt.reason
        if label is Label.UNPROVEN and is_open(part):
            reason = part.why
        source = self.quoted(quote)
        if label is not Label.UNPROVEN and (not records or source is None):
            # The run says so, but nothing that was stored shows it.
            label, reason = Label.UNPROVEN, "The stored events do not hold the record that settles this."
        evidence = tuple(by_key[key] for key in records) + ((source,) if source is not None else ())
        fields: dict[str, Any] = {
            "org_id": self._run.scope.org_id,
            "project_id": self._run.scope.project_id,
            "run_id": self._run.run_id,
            "message_id": self.message_id,
            "quote": quote,
            "claim": claim,
            "label": label,
            "required": receipt.required,
            "reason": reason,
            "extracted_by": read_by,
            "decided_by": f"referee/{__version__}",
            "evidence": evidence,
        }
        draft = ClaimReceipt(receipt_id="draft", **fields)
        # Named after its content: reading again gives the same record, and a new rule a new one.
        return replace(draft, receipt_id=f"claim-receipt-{draft.digest()[:32]}")


def _holds(recorded: Mapping[str, Any], used: Mapping[str, Any]) -> bool:
    """`to_run` leaves out fields whose name cannot be cited, but never changes one."""
    return all(name in recorded and sha256_of(recorded[name]) == sha256_of(used[name]) for name in used)


def _key(ref: EvidenceRef) -> tuple[Any, ...]:
    return ref.run_id, ref.record_id, ref.path, ref.quote


def _check(result: RunResult, receipts: Sequence[ClaimReceipt], log: _Log) -> Check:
    """The referee's finding, resting on stored events. It is never better than the receipts."""
    finding = next(item for item in result.findings if item.check == CHECK)
    status, summary, missing = finding.status, finding.summary, finding.missing
    refs = {_key(ref): ref for receipt in receipts for ref in receipt.evidence}
    message = log.quoted()
    if message is not None:
        refs.setdefault(_key(message), message)
    labels = {receipt.claim.id: receipt.label for receipt in receipts}
    lost = [r for r in result.receipts if labels.get(r.claim_id, r.label) is not r.label]
    still = any(receipt.label is Label.CONTRADICTED for receipt in receipts)
    if lost and (status is Status.MET or status is Status.NOT_MET and not still):
        status = Status.NOT_ASSESSED
        summary, missing = "The stored events do not settle every claim.", ("the events of the records",)
    clashing = [receipt for receipt in receipts if receipt.required and receipt.claim.id in log.in_doubt]
    if clashing and status is Status.NOT_ASSESSED:
        status, summary, missing = Status.INCONCLUSIVE, clashing[0].reason, ()
    if status not in (Status.NOT_ASSESSED, Status.NOT_APPLICABLE) and not refs:
        status = Status.NOT_ASSESSED
        summary, missing = "The final message is not in the stored events.", ("the final message",)
    return Check(CHECK, result.run_id, status, summary, tuple(refs.values()), missing)
