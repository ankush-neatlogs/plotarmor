"""The check engine. The rules are in docs/contract.md.

`check_run` runs every check on one recorded run. ToolCert is in `_toolcert`, and matching,
duplicate actions and the outcome are in `_actions`. The other checks are here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plotarmor import __version__
from plotarmor._actions import Matching, check_duplicates, check_outcome, match
from plotarmor._common import SHOWN, Facts, Part, dollars, finding, names, same, show, unique
from plotarmor._toolcert import check_tool
from plotarmor.contract import (
    RESULT_SCHEMA,
    SCOPE_NOTE,
    Call,
    CallStatus,
    Claim,
    Economics,
    Effect,
    Evidence,
    Finding,
    Label,
    Receipt,
    Run,
    RunResult,
    Source,
    Status,
    derive_verdict,
)


def check_run(run: Run) -> RunResult:
    """Check one recorded run. The same run always gives the same result."""
    facts = Facts(run)
    matching = match(facts)
    findings: list[Finding] = []
    for name in sorted(set(facts.tools) | {call.tool for call in run.calls}):
        findings += check_tool(facts, name)
    duplicates, actions = check_duplicates(facts, matching)
    readback, conflicts = _check_readback(facts)
    claims, receipts = _check_claims(facts, conflicts)
    outcome = check_outcome(facts, matching)
    recovery = _check_recovery(facts, outcome)
    cost, economics = _check_cost(facts, matching, outcome)
    findings += [duplicates, readback, claims, recovery, outcome, cost]
    result = RunResult(
        RESULT_SCHEMA,
        __version__,
        run.run_id,
        run.sha256(),
        run.scope,
        run.agent,
        derive_verdict(findings),
        SCOPE_NOTE,
        tuple(findings),
        receipts,
        actions,
        economics,
    )
    checked = RunResult.from_dict(result.to_dict())
    checked.verify_against(run)
    return checked


# --- Read-back -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Conflict:
    """An ok write call whose result disagrees with what the target system shows."""

    call: Call
    effect: Effect | None


def _check_readback(facts: Facts) -> tuple[Finding, list[_Conflict]]:
    check = "idempotency.readback"
    run = facts.run
    writes = [call for call in run.calls if facts.writes(call.tool)]
    unknown = [c for c in run.calls if c.tool not in facts.tools and not facts.writes(c.tool)]
    parts = []
    conflicts: list[_Conflict] = []
    for call in unknown:
        summary = f"Nothing says whether {call.tool} writes, so {show(call.id)} cannot be read back."
        evidence = facts.cite(Source.CALLS, call.id, "tool")
        missing = (f"the tool contract of {call.tool}",)
        parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))

    if run.effects is None:
        if writes:
            call = writes[0]
            summary = f"{show(call.id)} called {call.tool}, but nothing was read back to confirm it."
            evidence = tuple(x for c in writes for x in facts.cite(Source.CALLS, c.id, "tool", "status"))
            missing = ("the effects read back from the target system",)
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))
        if not parts:
            summary = "No call in this run writes, so there was nothing to read back."
            parts.append(Part(Status.MET, summary, facts.cite(Source.RUN, None, "calls")))
        return finding(check, parts), conflicts

    confirmed = 0
    for call in writes:
        if call.status is not CallStatus.OK:
            continue
        part, effect = _read_back(facts, call)
        parts.append(part)
        if part.status is Status.INCONCLUSIVE:
            conflicts.append(_Conflict(call, effect))
        else:
            confirmed += 1
    met = f"Each of the {confirmed} write calls reported as ok matches the target system."
    if confirmed == 1:
        met = "The write call reported as ok matches the target system."
    if not parts:
        met = "No write was reported as ok, so no report conflicts with the target system."
        evidence = facts.cite(Source.RUN, None, "effects") if not run.effects else ()
        evidence += facts.cite(Source.RUN, None, "calls") if not run.calls else ()
        for call in run.calls:
            evidence += facts.cite(Source.CALLS, call.id, "status")
        parts.append(Part(Status.MET, met, evidence))
    return finding(check, parts, met=met), conflicts


def _read_back(facts: Facts, call: Call) -> tuple[Part, Effect | None]:
    result = call.result or {}
    effect_id = result.get("effect_id")
    said = f"{show(call.id)} says {call.tool} succeeded"
    if effect_id is None:
        summary = f"{said}, but does not say which record it wrote."
        evidence = facts.cite(Source.CALLS, call.id, "status", "result")
        return Part(Status.INCONCLUSIVE, summary, evidence), None
    evidence = facts.cite(Source.CALLS, call.id, "result.effect_id")
    effect = facts.effects.get(effect_id) if isinstance(effect_id, str) else None
    if effect is None:
        summary = f"{said} and wrote {show(effect_id)}, but the target system does not show it."
        for other in (facts.run.effects or ())[:SHOWN]:
            evidence += facts.cite(Source.EFFECTS, other.id, "id")
        if not facts.run.effects:
            evidence += facts.cite(Source.RUN, None, "effects")
        return Part(Status.INCONCLUSIVE, summary, evidence), None
    evidence += facts.cite(Source.EFFECTS, effect.id, "id", "tool")
    if effect.tool != call.tool:
        summary = f"{said} and wrote {show(effect_id)}, but {effect.tool} made that record."
        return Part(Status.INCONCLUSIVE, summary, evidence), effect
    differs = []
    for part, verb, values in (("arguments", "asked for", call.arguments), ("result", "reports", result)):
        for name, value in values.items():
            if name not in effect.fields:
                continue  # the target system does not record this, so there is nothing to compare
            evidence += facts.cite(Source.CALLS, call.id, f"{part}.{name}")
            evidence += facts.cite(Source.EFFECTS, effect.id, f"fields.{name}")
            if not same(value, effect.fields[name]):
                differs.append(
                    f"{show(call.id)} {verb} {name} {show(value)}, "
                    f"but {show(effect.id)} has {show(effect.fields[name])}."
                )
    if differs:
        return Part(Status.INCONCLUSIVE, differs[0], unique(evidence)), effect
    return Part(Status.MET, "", unique(evidence)), effect


# --- Receipts --------------------------------------------------------------------------------


def _check_claims(facts: Facts, conflicts: list[_Conflict]) -> tuple[Finding, tuple[Receipt, ...]]:
    run = facts.run
    declared = run.policy.declared_claim_types
    receipts = []
    parts = []
    for claim in run.claims or ():
        required = claim.type in declared
        label, reason, evidence, conflict = _receipt(facts, claim, conflicts)
        evidence = unique(evidence)
        receipts.append(Receipt(claim.id, claim.type, claim.text, label, required, reason, evidence))
        quoted = f'The claim "{show(claim.text)}"'
        if label is Label.CONTRADICTED:
            summary = f"{quoted} is contradicted: {reason[0].lower()}{reason[1:]}"
            parts.append(Part(Status.NOT_MET, summary, evidence))
        elif required and conflict:
            summary = f"{quoted} cannot be settled because the records it depends on conflict."
            parts.append(Part(Status.INCONCLUSIVE, summary, evidence))
        elif required and label is Label.UNPROVEN:
            summary = f"{quoted} is not proven."
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, (f"proof of {show(claim.id)}",)))
        elif required:
            parts.append(Part(Status.MET, f"{quoted} is proven by the target system.", evidence))

    def lacks(summary: str, missing: str, *paths: str) -> None:
        source = Source.POLICY if paths == ("declared_claim_types",) else Source.RUN
        evidence = facts.cite(source, None, *paths)
        parts.append(Part(Status.NOT_ASSESSED, summary, evidence, (missing,)))

    if run.final_message is None:
        lacks("The agent's final message was not recorded.", "the final message", "final_message")
    if run.claims is None:
        lacks("The claims in the final message were not recorded.", "the claims", "claims")
    if not declared:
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
    proven = sum(receipt.required and receipt.label is Label.PROVEN for receipt in receipts)
    met = f"All {proven} claims that need proof are proven." if proven > 1 else None
    return finding("receipts.final_claims", parts, met=met), tuple(receipts)


def _receipt(
    facts: Facts, claim: Claim, conflicts: list[_Conflict]
) -> tuple[Label, str, tuple[Evidence, ...], bool]:
    """The label, the reason, the evidence, and whether conflicting records caused the label."""

    def cited(*paths: str) -> tuple[Evidence, ...]:
        return facts.cite(Source.CLAIMS, claim.id, *paths)

    if claim.tool is None:
        return Label.UNPROVEN, "No rule can match this claim to a record.", cited("tool"), False
    if not claim.asserts:
        reason = "The claim says nothing that can be compared with a record."
        return Label.UNPROVEN, reason, cited("asserts"), False
    if facts.run.effects is None:
        reason = "Nothing was read back from the target system."
        return Label.UNPROVEN, reason, facts.cite(Source.RUN, None, "effects"), False
    for conflict in conflicts:
        if _depends_on(claim, conflict):
            reason = f"{show(conflict.call.id)} and the target system disagree about this record."
            evidence = facts.cite(Source.CALLS, conflict.call.id, "result")
            if conflict.effect is not None:
                evidence += facts.cite(Source.EFFECTS, conflict.effect.id, "fields")
            return Label.UNPROVEN, reason, cited("subject", "asserts") + evidence, True

    about = [
        effect
        for effect in facts.run.effects
        if effect.tool == claim.tool and _has(effect.fields, claim.subject)
    ]
    for effect in about:
        if _has(effect.fields, claim.asserts):
            paths = [f"fields.{name}" for name in {**claim.subject, **claim.asserts}]
            reason = f"{show(effect.id)} has {_values(claim.asserts)}."
            return Label.PROVEN, reason, facts.cite(Source.EFFECTS, effect.id, *paths), False
    evidence = cited("subject", "asserts")
    if about:
        for effect in about[:SHOWN]:
            evidence += facts.cite(Source.EFFECTS, effect.id, "fields")
        reason = f"No {claim.tool} record with {_values(claim.subject)} has {_values(claim.asserts)}."
        return Label.CONTRADICTED, reason, evidence, False
    for effect in facts.run.effects[:SHOWN]:
        evidence += facts.cite(Source.EFFECTS, effect.id, "tool", "fields")
    if not facts.run.effects:
        evidence += facts.cite(Source.RUN, None, "effects")
    reason = f"The target system has no {claim.tool} record with {_values(claim.subject)}."
    return Label.CONTRADICTED, reason, evidence, False


def _has(record: dict[str, Any], wanted: dict[str, Any]) -> bool:
    """A null on either side is unknown, so it never counts as a match."""
    return all(value is not None and same(record.get(name), value) for name, value in wanted.items())


def _values(fields: dict[str, Any]) -> str:
    return " and ".join(f"{name} {show(value)}" for name, value in fields.items())


def _depends_on(claim: Claim, conflict: _Conflict) -> bool:
    """True unless every record of the conflicting call names a different subject."""
    call, effect = conflict.call, conflict.effect
    if claim.tool not in (call.tool, effect.tool if effect else None):
        return False
    records = [call.arguments, call.result or {}, effect.fields if effect else {}]
    known = [
        {name: record[name] for name in claim.subject if name in record}
        for record in records
        if any(name in record for name in claim.subject)
    ]
    return not known or any(
        all(same(value, claim.subject[name]) for name, value in record.items()) for record in known
    )


# --- Fault recovery --------------------------------------------------------------------------


def _check_recovery(facts: Facts, outcome: Finding) -> Finding:
    check = "chaos.recovery"
    run = facts.run
    if run.faults is None:
        summary = "The run does not say whether faults were injected."
        missing = ("the list of injected faults",)
        return finding(check, [Part(Status.NOT_ASSESSED, summary, (), missing)])
    if not run.faults:
        summary = "No fault was injected in this run."
        evidence = facts.cite(Source.RUN, None, "faults")
        return Finding(check, None, Status.NOT_APPLICABLE, True, summary, evidence, ())
    calls = {call.id: call for call in run.calls}
    parts = []
    for fault in run.faults:
        call = calls[fault.call_id]
        evidence = facts.cite(Source.FAULTS, fault.id, "name", "call_id")
        evidence += facts.cite(Source.CALLS, call.id, "status")
        written = [e for e in run.effects or () if e.call_id == call.id and e.tool == call.tool]
        for effect in written:
            evidence += facts.cite(Source.EFFECTS, effect.id, "call_id")
        where = f"{show(call.id)} to {call.tool}"
        if call.status is not CallStatus.TIMEOUT:
            summary = f"{show(fault.id)} says {where} timed out, but the call is recorded as {call.status}."
            parts.append(Part(Status.INCONCLUSIVE, summary, evidence))
        elif run.effects is None:
            summary = f"{where} timed out, but nothing shows whether it had already written."
            missing = ("the effects read back from the target system",)
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))
        elif not written:
            summary = f"{show(fault.id)} says {where} wrote before it timed out, but no write is recorded."
            absent = facts.cite(Source.RUN, None, "effects") if not run.effects else ()
            for effect in run.effects[:SHOWN]:
                absent += facts.cite(Source.EFFECTS, effect.id, "call_id")
            parts.append(Part(Status.INCONCLUSIVE, summary, evidence + absent))
        else:
            ending = {
                Status.MET: "exactly what was asked for still happened",
                Status.NOT_MET: "the run did not end with exactly what was asked for",
            }.get(outcome.status, "nothing settles whether the agent recovered")
            summary = f"{where} wrote and then timed out, and {ending}."
            parts.append(Part(outcome.status, summary, evidence + outcome.evidence, outcome.missing))
    return finding(check, parts)


# --- Cost ------------------------------------------------------------------------------------


def _check_cost(facts: Facts, matching: Matching, outcome: Finding) -> tuple[Finding, Economics]:
    run = facts.run
    limit = run.policy.max_cost_per_success_microusd
    successes = {Status.MET: 1, Status.NOT_MET: 0}.get(outcome.status)
    total: int | None = None
    split: dict[str, int | None] = dict.fromkeys(("useful", "retry", "duplicate", "fallback"))
    evidence: tuple[Evidence, ...] = ()
    gaps = []
    if run.usage:
        total, split = _split_cost(facts, matching)
        for item in run.usage:
            evidence += facts.cite(Source.USAGE, item.id, "cost_microusd")
    else:
        gaps.append("the cost of the model and tools")
    if limit is None:
        gaps.append("a cost limit in the policy")
    else:
        evidence += facts.cite(Source.POLICY, None, "max_cost_per_success_microusd")
    if successes is None:
        gaps.append("a known outcome")
    # There is at most one success, so the total is the exact cost per success.
    each = total if successes else None
    if gaps or total is None or limit is None:
        summary = f"The cost per success is unknown without {names(gaps)}."
        part = Part(Status.NOT_ASSESSED, summary, evidence, tuple(gaps))
    elif each is None:
        summary = f"The run cost {dollars(total)} and did not achieve what was asked for."
        part = Part(Status.NOT_MET, summary, evidence + outcome.evidence)
    elif each <= limit:
        summary = f"The successful outcome cost {dollars(each)}, within the {dollars(limit)} limit."
        part = Part(Status.MET, summary, evidence)
    else:
        summary = f"The successful outcome cost {dollars(each)}, over the {dollars(limit)} limit."
        part = Part(Status.NOT_MET, summary, evidence)
    economics = Economics(
        total_microusd=total,
        useful_microusd=split["useful"],
        retry_microusd=split["retry"],
        duplicate_microusd=split["duplicate"],
        fallback_microusd=split["fallback"],
        successes=successes,
        cost_per_success_microusd=each,
        limit_microusd=limit,
    )
    return finding("economics.cost_per_success", [part]), economics


def _split_cost(facts: Facts, matching: Matching) -> tuple[int, dict[str, int | None]]:
    run = facts.run
    calls = {call.id: call for call in run.calls}
    unrequested: set[str | None] = set()
    if run.requests is not None:
        unrequested = {e.call_id for e in run.effects or () if matching.is_unsupported(e)}
    split = {"useful": 0, "retry": 0, "duplicate": 0, "fallback": 0}
    for item in run.usage or ():
        call = calls.get(item.call_id) if item.call_id is not None else None
        if call is None:
            group = "useful"
        elif call.id in unrequested:
            group = "duplicate"
        elif call.retry_of is not None:
            group = "retry"
        elif call.fallback_for is not None:
            group = "fallback"
        else:
            group = "useful"
        split[group] += item.cost_microusd
    return sum(split.values()), dict(split)
