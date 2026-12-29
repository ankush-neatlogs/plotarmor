"""The claims of the final message, held against the effects in the target system.

docs/contract.md has the table. A claim is compared with the records only: nothing that the agent or a
model says about it counts.
"""

from __future__ import annotations

import re
from dataclasses import replace
from itertools import islice
from typing import Any

from plotarmor._common import (
    SHOWN,
    Conflict,
    Facts,
    Index,
    Part,
    finding,
    names,
    positions,
    same,
    show,
    times,
    unique,
    values,
)
from plotarmor.contract import (
    Claim,
    Effect,
    Evidence,
    Finding,
    Label,
    Receipt,
    Run,
    Source,
    Status,
    whole,
)

# A claim that lists more than this, such as recipients, is compared as a whole only.
_MAX_SPLIT = 100

# A record with one of these fields can say itself that the thing is not done. Then it proves nothing. Every
# other value counts as done, also one that nobody here knows: a system has its own words.
_STATES = ("status", "state")
_NOT_DONE = frozenset(
    "fail failed failure error errored exception unsuccessful aborted crashed killed timeout timed"
    " declined denied rejected refused blocked bounce bounced undelivered undeliverable dropped suppressed unsent"
    " canceled cancelled canceling cancelling voided reversed expired"
    " processing pending queued waiting awaiting waitlisted progress running review hold deferred requested initiated"
    " requires unpaid unconfirmed unfulfilled tentative incomplete partially draft".split()
)
_HONEST = frozenset(("no error", "error free", "not required"))  # whole values that only look like one of these
# What a tool does is no failure of the tool: `cancel_order` with the status "canceled", or `start_export` with
# "running". The first word of its name says what it does, or the last one after a word such as "place", as in
# `place_hold`. `release_hold` and `undo_cancel` do the opposite. If it is not clear, nothing is proven.
_DO = frozenset("place put create make add".split())
_ENDED = ("canceled", "cancelled")
_STARTED = ("running", "queued", "progress")
_DOES = {
    "cancel": _ENDED, "cancellation": _ENDED, "delete": _ENDED, "terminate": _ENDED,
    "start": _STARTED, "launch": _STARTED, "trigger": _STARTED,
    "queue": ("queued", "waiting"), "enqueue": ("queued", "waiting"), "hold": ("hold",),
    "request": ("requested",), "initiate": ("initiated",), "draft": ("draft",), "defer": ("deferred",),
    "void": ("voided",), "reverse": ("reversed",), "expire": ("expired",), "abort": ("aborted",), "kill": ("killed",),
    "decline": ("declined",), "deny": ("denied",), "reject": ("rejected",), "refuse": ("refused",),
    "block": ("blocked",), "drop": ("dropped",), "suppress": ("suppressed",), "bounce": ("bounced",),
}  # fmt: skip
# After "process" or "submit" the last word is the thing, and not what was done with it. These three are clear.
_NAMED = {
    ("process", "cancellation"): _ENDED, ("submit", "request"): ("requested",), ("create", "run"): ("queued",),
}  # fmt: skip
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")  # also those of "refundFailed" and "REFUND_FAILED"
_NOT_SHOWN = "it is not done, so the statement is not proven."

# The label, the reason, the evidence, and whether conflicting records caused the label.
_Label = tuple[Label, str, tuple[Evidence, ...], bool]


def _complete_message(run: Run) -> bool:
    return run.final_message is not None and run.claims is not None and not run.unclassified_text


def _same_claim_subject(one: Claim, other: Claim) -> bool:
    def tokens(text: str) -> set[str]:
        return set(re.findall(r"(?<!\w)[A-Za-z]+[-_][A-Za-z0-9_-]+(?!\w)", text))

    first, second = tokens(one.text), tokens(other.text)
    return bool(first & second)
def check_claims(facts: Facts, conflicts: list[Conflict]) -> tuple[Finding, tuple[Receipt, ...]]:
    run = facts.run
    declared = run.policy.declared_claim_types
    records = _Records(facts, conflicts)
    receipts = []
    parts = []
    claims = run.claims or ()
    implicit = not declared and _complete_message(run)
    for claim in claims:
        owner_required = claim.type in declared
        if claim.type.endswith("_denied") and not owner_required:
            owner_required = any(
                not other.denied
                and other.type in declared
                and _same_claim_subject(claim, other)
                for other in claims
                if other.id != claim.id
            )
        checked = owner_required or implicit
        required = owner_required
        label, reason, evidence, conflict = _Judge(facts, claim, records).label()
        evidence = unique(evidence)
        receipts.append(Receipt(claim.id, claim.type, claim.text, label, required, reason, evidence))
        quoted = f'The claim "{show(claim.text)}"'
        if label is Label.CONTRADICTED:
            summary = f"{quoted} is contradicted: {reason[0].lower()}{reason[1:]}"
            parts.append(Part(Status.NOT_MET, summary, evidence))
        elif checked and conflict:
            summary = f"{quoted} cannot be settled because the records it depends on conflict."
            parts.append(Part(Status.INCONCLUSIVE, summary, evidence))
        elif checked and label is Label.UNPROVEN:
            summary = f"{quoted} is not proven."
            if reason.endswith(_NOT_SHOWN):  # the record is there, so say what is wrong with it
                summary += f" {reason}"
            missing = (f"proof of {show(claim.id)}",)
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))
        elif checked:
            parts.append(Part(Status.MET, f"{quoted} is proven by the target system.", evidence))

    def lacks(summary: str, missing: str, *paths: str) -> None:
        source = Source.POLICY if paths == ("declared_claim_types",) else Source.RUN
        evidence = facts.cite(source, None, *paths)
        parts.append(Part(Status.NOT_ASSESSED, summary, evidence, (missing,)))

    if run.final_message is None:
        lacks("The agent's final message was not recorded.", "the final message", "final_message")
    if run.claims is None:
        lacks("The claims in the final message were not recorded.", "the claims", "claims")
    if not declared and not implicit:
        lacks(
            "The policy does not say which claims must be proven.",
            "the claim types that must be proven",
            "declared_claim_types",
        )
    if run.unclassified_text:
        text = show(run.unclassified_text[0])
        lacks(
            f'The final message says "{text}", which could not be classified and may be a claim.',
            "a classification of all the text in the final message",
            "unclassified_text",
        )
    if declared and run.claims and not any(receipt.required for receipt in receipts):
        kinds = names(declared)
        lacks(f"The agent made claims, but none of type {kinds}.", f"a claim of type {kinds}", "claims")
    if not parts:
        empty = facts.cite(Source.RUN, None, "claims", "final_message")
        parts.append(Part(Status.MET, "The final message makes no claims.", empty))
    proven = sum((claim.type in declared or implicit) and receipt.label is Label.PROVEN for claim, receipt in zip(claims, receipts, strict=True))
    met = f"All {proven} claims that need proof are proven." if proven > 1 else None
    return finding("receipts.final_claims", parts, met=met), tuple(receipts)


class _Records:
    """The effects and the conflicts, indexed so that each claim is compared with all of them."""

    def __init__(self, facts: Facts, conflicts: list[Conflict]) -> None:
        self.effects = facts.run.effects or ()
        self.conflicts = conflicts
        self.effect_index = Index(members=True)
        self.conflict_index = Index(members=True)
        for i, effect in enumerate(self.effects):
            self.effect_index.add(i, effect.tool, {**effect.fields, "effect_id": effect.id})
        for i, conflict in enumerate(conflicts):
            call, other = conflict.call, conflict.effect
            for tool in {call.tool, other.tool if other else call.tool}:
                for fields in (call.arguments, call.result or {}, other.fields if other else {}):
                    self.conflict_index.add(i, tool, fields)

    def compare(self, claim: Claim, *fields: dict[str, Any]) -> tuple[int, int, int]:
        """The records of the claim's tool with all of these values, with another one, and the rest."""
        every = self.effect_index.of(claim.tool or "")
        equal, different = every, 0
        for part in fields:
            same, other, _ = self.effect_index.compare(claim.tool or "", part)
            equal, different = equal & same, different | other
        return equal, different, every & ~equal & ~different

    def first(self, found: int, limit: int = SHOWN) -> list[Effect]:
        return [self.effects[i] for i in islice(positions(found), limit)]


class _Judge:
    """Finds the label of one claim. The first rule that applies decides."""

    def __init__(self, facts: Facts, claim: Claim, records: _Records) -> None:
        self.facts, self.claim, self.records = facts, claim, records
        self.tool = claim.tool or ""

    def label(self) -> _Label:
        claim, facts = self.claim, self.facts
        if claim.tool is None:
            return self.unproven("No rule can match this claim to a record.", self.cited("tool"))
        if not claim.asserts and not claim.denied and claim.count is None:
            reason = "The claim says nothing that can be compared with a record."
            return self.unproven(reason, self.cited("asserts"))
        if facts.run.effects is None:
            reason = "Nothing was read back from the target system."
            return self.unproven(reason, facts.cite(Source.RUN, None, "effects"))
        equal, _, unknown = self.records.conflict_index.compare(claim.tool, claim.subject)
        if equal | unknown:
            conflict = self.records.conflicts[next(positions(equal | unknown))]
            reason = f"{show(conflict.call.id)} and the target system disagree about this record."
            evidence = facts.cite(Source.CALLS, conflict.call.id, "status")
            evidence += self.compared([conflict.effect] if conflict.effect else [], claim.subject)
            return Label.UNPROVEN, reason, evidence, True
        contract = facts.tools.get(claim.tool)
        if contract is not None and not facts.writes(claim.tool):
            evidence = self.cited("subject", "asserts")
            evidence += facts.cite(Source.TOOLS, contract.name, "side_effect")
            return self.unproven(f"{contract.name} only reads, so it leaves no record.", evidence)
        if claim.denied:
            return self.denied()
        if claim.count is not None or claim.total:
            return self.counted()
        return self.one_record()

    # --- What a claim can say -----------------------------------------------------------------------

    def one_record(self) -> _Label:
        """There is a record like this."""
        subject, asserts = self.claim.subject, self.claim.asserts
        about, _, maybe = self.records.compare(self.claim, subject)
        holds, differs, _ = self.records.compare(self.claim, asserts)
        if about & holds:
            effect = self.first_done(about & holds)
            if effect is None:
                return self.may_not_be_done(about & holds)
            paths = [f"fields.{name}" for name in {**asserts, **subject}]
            evidence = self.facts.cite(Source.EFFECTS, effect.id, "id", *paths[:SHOWN])
            return Label.PROVEN, f"{show(effect.id)} has {values(asserts)}.", evidence, False
        several = self.each_item() or self.sum_of_some()
        if several is not None:
            return several
        if about & differs:
            evidence = self.compared(self.records.first(about & differs), asserts)
            reason = f"No {self.tool} record with {values(subject)} has {values(asserts)}."
            return Label.CONTRADICTED, reason, evidence, False
        if about or maybe:
            effect = self.records.first(about or maybe)[0]
            return self.not_comparable(effect, asserts if about else subject)
        return self.nothing_like_it()

    def each_item(self) -> _Label | None:
        """An email to two people may be one record or two. So a claim with a list is also true if it is
        true for each item."""
        lists = [
            (part, name, value)
            for part in ("subject", "asserts")
            for name, value in getattr(self.claim, part).items()
            if isinstance(value, list)
        ]
        found = {name for _, name, _ in lists}
        if len(found) != 1 or not all(1 < len(value) <= _MAX_SPLIT for _, _, value in lists):
            return None
        wanted = lists[0][2]
        if any(not same(value, wanted) for _, _, value in lists):
            return None
        labels = []
        for item in wanted:
            parts = {part: getattr(self.claim, part) | {name: item} for part, name, _ in lists}
            labels.append(_Judge(self.facts, replace(self.claim, **parts), self.records).label())
        for label in (Label.CONTRADICTED, Label.UNPROVEN):
            for found_label, reason, evidence, conflict in labels:
                if found_label is label:
                    return label, reason, evidence, conflict
        evidence = tuple(item for _, _, items, _ in labels for item in items)
        return Label.PROVEN, f"There is a record for each {lists[0][1]} in the claim.", evidence, False

    def sum_of_some(self) -> _Label | None:
        """A refund of $50 may be one of $20 and one of $30. None if the claim can only mean one record."""
        amounts = [name for name, value in self.claim.asserts.items() if _is_number(value)]
        others = {name: value for name, value in self.claim.asserts.items() if name not in amounts}
        alike, _, unclear = self.records.compare(self.claim, self.claim.subject, others)
        if not amounts or alike.bit_count() < 2:
            return None
        if any(name not in self.claim.adds_up for name in amounts):
            evidence = self.compared(self.records.first(alike), self.claim.asserts)
            reason = f"No single record has {values(self.claim.asserts)}, but several are like it."
            return self.unproven(f"{reason} Nothing says if they add up.", evidence)
        found = self.sum_of_all(alike, unclear, amounts)
        if found[0] is Label.CONTRADICTED and alike.bit_count() > 2 and self.may_be_some(alike, amounts):
            return self.unproven(f"{found[1]} It may mean some of them.", found[2])
        return found

    def may_be_some(self, records: int, amounts: list[str]) -> bool:
        """Some of the records together may make the amount, and the claim does not say which."""
        parts = [self.records.effects[i].fields for i in positions(records)]
        negative = any(fields[name] < 0 for fields in parts for name in amounts)
        return negative or any(self.claim.asserts[n] < sum(fields[n] for fields in parts) for n in amounts)

    def counted(self) -> _Label:
        """There are exactly so many records like this, or this is what they add up to."""
        claim = self.claim
        summed = list(claim.adds_up) if claim.total else []
        others = {name: value for name, value in claim.asserts.items() if name not in summed}
        equal, _, unclear = self.records.compare(claim, claim.subject, others)
        if not_done := self.not_done(equal):
            return self.may_not_be_done(not_done)
        if claim.count is not None:
            least, most = equal.bit_count(), (equal | unclear).bit_count()
            evidence = self.compared(self.records.first(equal | unclear), claim.subject | others)
            if not equal | unclear:
                evidence += self.other_records()
            if least > claim.count or most < claim.count:
                count = times(least) if least == most else f"between {least} and {most} times"
                reason = f"The claim says {times(claim.count)}, but the target system shows it {count}."
                return Label.CONTRADICTED, reason, evidence, False
            if unclear:
                return self.not_comparable(self.records.first(unclear)[0], claim.subject | others)
            if not claim.total:
                reason = f"The target system shows it {times(claim.count)}."
                return Label.PROVEN, reason, evidence, False
        if equal or unclear:
            return self.sum_of_all(equal, unclear, summed)
        about, _, _ = self.records.compare(claim, claim.subject)
        if not about:
            return self.nothing_like_it()
        reason = f"No {self.tool} record with {values(claim.subject)} has {values(others)}."
        return Label.CONTRADICTED, reason, self.compared(self.records.first(about), others), False

    def denied(self) -> _Label:
        """There is no record like this."""
        claim = self.claim
        equal, _, unclear = self.records.compare(claim, claim.subject, claim.asserts)
        wanted = claim.subject | claim.asserts
        if equal:
            effect = self.first_done(equal)
            if effect is None:  # it may well be the failure that the agent speaks of
                return self.may_not_be_done(equal)
            reason = f"The claim says that it did not happen, but {show(effect.id)} has {values(wanted)}."
            return Label.CONTRADICTED, reason, self.compared([effect], wanted), False
        about, _, maybe = self.records.compare(claim, claim.subject)
        if unclear or about or maybe:
            effect = self.records.first(unclear or about or maybe)[0]
            reason = f"{show(effect.id)} is about the same thing, so the claim may not be the whole story."
            return self.unproven(reason, self.compared([effect], wanted))
        calls = [call for call in self.facts.run.calls if call.tool == self.tool]
        seen = calls or self.records.effect_index.of(self.tool)
        if not seen or self.tool not in self.facts.tools:
            # A tool that was not called, or has no contract, may not have been read back at all.
            reason = f"Nothing shows that anyone looked for records of {self.tool}."
            return self.unproven(reason, self.cited("tool") + self.other_records())
        reason = f"The target system has no {self.tool} record with {values(claim.subject)}."
        evidence = tuple(x for c in calls[:SHOWN] for x in self.facts.cite(Source.CALLS, c.id, "status"))
        return Label.PROVEN, reason, self.cited("subject") + evidence + self.other_records(), False

    # --- Shared ---------------------------------------------------------------------------------------

    def state(self, effect: Effect) -> str | None:
        """The field in which the record says that it is not done. A field that the claim itself names is
        compared like any other one."""
        said = {**self.claim.subject, **self.claim.asserts}
        declared = self.facts.status_detail(self.tool)
        status = self.facts.status_state(self.tool, effect.fields)
        if declared is not None and declared[0] not in said:
            if status != "done":
                return declared[0]
            return None
        tool = tuple(word.lower() for word in _WORDS.findall(self.tool)) or ("",)
        fine = _NAMED.get(tool) or _DOES.get(tool[-1] if tool[0] in _DO else tool[0], ())
        for name in _STATES:
            value = effect.fields.get(name)
            if not isinstance(value, str) or name in said:
                continue
            words = [word.lower() for word in _WORDS.findall(value)]
            if " ".join(words) in _HONEST:
                continue
            if "not" in words[:-1] or any(word in _NOT_DONE and word not in fine for word in words):
                return name
        return None

    def first_done(self, found: int) -> Effect | None:
        effects = (self.records.effects[i] for i in positions(found))
        return next((effect for effect in effects if self.state(effect) is None), None)

    def not_done(self, found: int) -> int:
        """The first of these records that says that it is not done, or 0."""
        return next((1 << i for i in positions(found) if self.state(self.records.effects[i]) is not None), 0)

    def may_not_be_done(self, found: int) -> _Label:
        effect = self.records.first(found)[0]
        name = self.state(effect) or ""
        value = effect.fields.get(name, "missing")
        reason = f"The record {show(effect.id)} has the {name} {show(value)}: {_NOT_SHOWN}"
        unknown = self.facts.status_state(effect.tool, effect.fields) == "unknown"
        paths = ("id", f"fields.{name}") if name in effect.fields else ("id", "fields")
        return self.unproven(reason, self.facts.cite(Source.EFFECTS, effect.id, *paths), unknown)

    def sum_of_all(self, alike: int, unclear: int, names_: list[str]) -> _Label:
        """Whether the fields add up to the claim over these records. `unclear` may belong to them."""
        fields = {name: self.claim.asserts[name] for name in names_}
        effects = [self.records.effects[i] for i in positions(alike)]
        evidence = self.compared(effects[:SHOWN], fields)
        if not_done := self.not_done(alike):
            return self.may_not_be_done(not_done)
        gaps = self.records.first(unclear) + [
            effect
            for effect in effects
            if any(not _is_whole(effect.fields.get(name)) for name in fields)
        ]
        if gaps:
            reason = f"{names(names_)} cannot be added up without {show(gaps[0].id)}."
            return self.unproven(reason, evidence)
        sums = {name: sum(effect.fields[name] for effect in effects) for name in fields}
        text = f"{len(effects)} {self.tool} records add up to {values(sums)}."
        if all(same(sums[name], value) for name, value in fields.items()):
            return Label.PROVEN, text, evidence, False
        return Label.CONTRADICTED, text, evidence, False

    def nothing_like_it(self) -> _Label:
        """Every record of the tool has another subject, or the target system shows none at all."""
        reason = f"The target system has no {self.tool} record with {values(self.claim.subject)}."
        others = self.records.first(self.records.effect_index.of(self.tool))
        evidence = self.compared(others, self.claim.subject) + (() if others else self.other_records())
        return Label.CONTRADICTED, reason, evidence, False

    def other_records(self) -> tuple[Evidence, ...]:
        """What the target system shows instead."""
        effects = self.facts.run.effects or ()
        if not effects:
            return self.facts.cite(Source.RUN, None, "effects")
        return tuple(x for e in effects[:SHOWN] for x in self.facts.cite(Source.EFFECTS, e.id, "tool"))

    def not_comparable(self, effect: Effect, fields: dict[str, Any]) -> _Label:
        absent = [k for k, v in fields.items() if v is None or effect.fields.get(k) is None]
        partly = [k for k, v in fields.items() if k not in absent and not same(v, effect.fields[k])]
        reason = f"{names(absent or partly)} cannot be compared between the claim and {show(effect.id)}."
        return self.unproven(reason, self.compared([effect], fields))

    def unproven(self, reason: str, evidence: tuple[Evidence, ...], conflict: bool = False) -> _Label:
        return Label.UNPROVEN, reason, evidence, conflict

    def cited(self, *paths: str) -> tuple[Evidence, ...]:
        return self.facts.cite(Source.CLAIMS, self.claim.id, *paths)

    def compared(self, effects: list[Effect], wanted: dict[str, Any]) -> tuple[Evidence, ...]:
        """The claim, and the fields of the effects that decided against it or were compared."""
        found: tuple[Evidence, ...] = ()
        for effect in effects:
            both = [name for name in wanted if name in effect.fields]
            deciding = [name for name in both if not same(wanted[name], effect.fields[name])] or both
            paths = [f"fields.{name}" for name in deciding[:SHOWN]]
            found += self.facts.cite(Source.EFFECTS, effect.id, "id")
            found += self.facts.short(self.facts.cite(Source.EFFECTS, effect.id, *paths))
        return self.cited("subject", "asserts") + found[:SHOWN]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_whole(value: Any) -> bool:
    return _is_number(value) and isinstance(whole(value), int)
