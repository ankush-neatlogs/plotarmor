"""The check engine. The rules are in docs/contract.md.

`check_run` runs every check on one recorded run. ToolCert is in `_toolcert`, the claims are in
`_claims`, and matching, duplicate actions and the outcome are in `_actions`. The other checks are here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from itertools import groupby
from typing import Any

from plotarmor import __version__
from plotarmor._actions import Matching, check_duplicates, check_outcome, match
from plotarmor._claims import check_claims
from plotarmor._common import (
    SHOWN,
    Conflict,
    Facts,
    Part,
    describe,
    dollars,
    finding,
    names,
    same,
    show,
)
from plotarmor._toolcert import check_tools
from plotarmor.contract import (
    RESULT_SCHEMA,
    SCOPE_NOTE,
    Call,
    CallStatus,
    Economics,
    Effect,
    Evidence,
    Fault,
    Finding,
    Run,
    RunResult,
    Source,
    Status,
    _optional_for_run,
    canonical_json,
    derive_verdict,
)


def check_run(run: Run) -> RunResult:
    """Check one recorded run. The same run always gives the same result."""
    facts = Facts(run)
    matching = match(facts)
    findings = check_tools(facts)
    duplicates, actions = check_duplicates(facts, matching)
    readback, conflicts = _check_readback(facts)
    claims, receipts = check_claims(facts, conflicts)
    outcome = check_outcome(facts, matching)
    action_outcome = _action_outcome(run, matching, outcome)
    recovery = _check_recovery(facts, matching, action_outcome)
    cost, economics = _check_cost(facts, matching, action_outcome)
    findings += [duplicates, readback, claims, recovery, outcome, cost]
    findings = _order_findings(run, findings)
    findings = [
        replace(finding, required=False)
        if finding.required
        and _optional_for_run(
            replace(finding, required=False), run, findings, actions, receipts
        )
        else finding
        for finding in findings
    ]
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


def _action_outcome(run: Run, matching: Matching, outcome: Finding) -> Finding:
    """Treat agent-chosen words as open text for checks that judge the action itself."""
    if (
        outcome.status is not Status.NOT_ASSESSED
        or not matching.worded_different
        or run.requests is None
        or run.effects is None
        or any(effect.id not in matching.covered for effect in run.effects)
        or any(len(matching.supported[request.id]) != request.count for request in run.requests)
    ):
        return outcome
    return replace(outcome, status=Status.MET, required=True, missing=())
def _order_findings(run: Run, findings: list[Finding]) -> list[Finding]:
    """Unknown cross-run order makes every dependent check inconclusive."""
    if not run.order_unknown:
        return findings
    dependent = {
        "toolcert.idempotency",
        "idempotency.no_duplicate_actions",
        "idempotency.readback",
        "receipts.final_claims",
        "chaos.recovery",
        "outcome.requested_effects",
        "economics.cost_per_success",
    }
    evidence = Facts(run).cite(Source.RUN, None, "order_unknown")
    summary = "The order of events from different runs is not recorded, so this check is inconclusive."
    return [
        replace(finding, status=Status.INCONCLUSIVE, summary=summary, evidence=evidence, missing=())
        if finding.check in dependent and finding.status is not Status.NOT_MET
        else finding
        for finding in findings
    ]


def _readable_identity(facts: Facts, tool: str, arguments: Mapping[str, Any], fields: Mapping[str, Any]) -> bool:
    identity = facts.run.policy.identity_fields.get(tool, ())
    return bool(identity) and any(
        name in arguments
        and arguments[name] is not None
        and name in fields
        and fields[name] is not None
        for name in identity
    )


# After these faults, the result that the agent got is not what the tool said.
_CHANGED_RESULT = {"malformed_json", "missing_fields", "stale_result", "out_of_order"}


def _check_readback(facts: Facts) -> tuple[Finding, list[Conflict]]:
    check = "idempotency.readback"
    run = facts.run
    writes = [call for call in run.calls if facts.writes(call.tool)]
    unknown = [c for c in run.calls if c.tool not in facts.tools and not facts.writes(c.tool)]
    parts = []
    conflicts: list[Conflict] = []
    for call in unknown:
        summary = f"Nothing says whether {call.tool} writes, so {show(call.id)} cannot be read back."
        evidence = facts.cite(Source.CALLS, call.id, "tool")
        missing = (f"the tool contract of {call.tool}",)
        parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))

    for call in run.calls:
        hidden = [effect_id for effect_id in call.extra_effect_ids if effect_id not in facts.effects]
        if hidden:
            # Those that are among the effects are held against the requests like any other.
            summary = f"The Shield found {names(hidden)} at {show(call.id)}, which no permitted write "
            summary += "explains, and the effects of the run do not show it."
            evidence = facts.cite(Source.CALLS, call.id, "extra_effect_ids")
            parts.append(Part(Status.INCONCLUSIVE, summary, evidence))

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

    # Compare each effect with the call it names, and with each ok call that reports it. After a
    # retry with the same key these are two calls. A dict keeps the order and drops repeats.
    pairs: dict[tuple[str, str], tuple[Call, Effect]] = {}
    content_matched: dict[str, Effect] = {}
    linked = {
        call.result["effect_id"]
        for call in writes
        if call.answered_from is not None and call.result and isinstance(call.result.get("effect_id"), str)
    }
    for effect in run.effects:
        if effect.call_id is None and effect.id in linked:
            continue  # another run of the same work wrote it. The call that was answered is compared below
        source = facts.calls.get(effect.call_id) if effect.call_id is not None else None
        if source is not None and source.tool == effect.tool and source.status is CallStatus.OK and not (
            isinstance(source.result, dict) and isinstance(source.result.get("effect_id"), str)
        ):
            continue
        if effect.call_id is None:
            summary = f"Nothing shows which call wrote {show(effect.id)}, or if this run did."
            evidence = facts.cite(Source.EFFECTS, effect.id, "call_id")
            missing = (f"the call that wrote {show(effect.id)}",)
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))
        else:
            pairs[effect.call_id, effect.id] = (facts.calls[effect.call_id], effect)
    changed = {f.call_id: f for f in run.faults or () if f.name in _CHANGED_RESULT and f.effect_ids}
    for call in writes:
        if call.status is not CallStatus.OK or call.id in changed:
            continue
        result_value = call.result if isinstance(call.result, dict) else {}
        effect_id = result_value.get("effect_id")
        effect_id_present = "effect_id" in result_value and result_value.get("effect_id") is not None
        if isinstance(effect_id, str) and effect_id in facts.effects:
            continue
        if effect_id_present:
            parts.append(_unconfirmed(facts, call, effect_id))
            conflicts.append(Conflict(call, None))
            continue
        call_effects = [effect for effect in run.effects if effect.call_id == call.id and effect.tool == call.tool]
        if len(call_effects) == 1 and _readable_identity(
            facts, call.tool, call.arguments, call_effects[0].fields
        ) and same(call.arguments, call_effects[0].fields):
            content_matched[call.id] = call_effects[0]
            continue
        if len(call_effects) == 1:
            parts.append(_unconfirmed(facts, call, effect_id))
            conflicts.append(Conflict(call, call_effects[0]))
            continue
        if len(call_effects) > 1:
            evidence = tuple(
                item
                for effect in call_effects[:SHOWN]
                for item in facts.cite(Source.EFFECTS, effect.id, "call_id", "fields")
            )
            parts.append(
                Part(
                    Status.INCONCLUSIVE,
                    f"{show(call.id)} says {call.tool} succeeded, but more than one record names that call.",
                    evidence,
                )
            )
            conflicts.append(Conflict(call, call_effects[0]))
            continue
        candidates = [
            effect
            for effect in run.effects
            if effect.call_id is None and effect.tool == call.tool and same(call.arguments, effect.fields)
        ]
        if len(candidates) == 1 and _readable_identity(facts, call.tool, call.arguments, candidates[0].fields):
            pairs[call.id, candidates[0].id] = (call, candidates[0])
            continue
        if len(candidates) == 1:
            parts.append(_unconfirmed(facts, call, effect_id))
            conflicts.append(Conflict(call, candidates[0]))
            continue
        if len(candidates) > 1:
            evidence = tuple(
                item
                for effect in candidates[:SHOWN]
                for item in facts.cite(Source.EFFECTS, effect.id, "call_id", "fields")
            )
            parts.append(
                Part(
                    Status.INCONCLUSIVE,
                    f"{show(call.id)} says {call.tool} succeeded, but multiple records match its arguments.",
                    evidence,
                )
            )
            conflicts.append(Conflict(call, candidates[0]))
            continue
        parts.append(_unconfirmed(facts, call, effect_id))
        conflicts.append(Conflict(call, None))

    for call in writes:
        if call.status is not CallStatus.OK:
            continue
        told = changed[call.id].effect_ids if call.id in changed else ((call.result or {}).get("effect_id"),)
        for effect_id in told:
            if effect_id is None and (call.id in content_matched or any(key[0] == call.id for key in pairs)):

                continue
            reported = facts.effects.get(effect_id) if isinstance(effect_id, str) else None
            if reported is None:
                parts.append(_unconfirmed(facts, call, effect_id))
                conflicts.append(Conflict(call, None))
            else:
                pairs[call.id, reported.id] = (call, reported)
    for call, effect in pairs.values():
        part = _compare(facts, call, effect, changed.get(call.id))
        parts.append(part)
        if part.status is Status.INCONCLUSIVE:
            conflicts.append(Conflict(call, effect))

    for call_id, effect in content_matched.items():
        evidence = facts.cite(Source.CALLS, call_id, "arguments", "result") + facts.cite(Source.EFFECTS, effect.id, "fields")
        summary = f"The answer to {show(call_id)} names no record, and {show(effect.id)} has exactly the values of the call."
        parts.append(Part(Status.MET, summary, evidence))

    met = f"All {len(run.effects)} recorded writes match the calls that made them."
    if len(run.effects) == 1:
        met = f"The recorded write {show(run.effects[0].id)} matches the call that made it."
    if not parts:
        met = "No write was reported as ok, and the target system shows none."
        evidence = facts.cite(Source.RUN, None, "effects")
        evidence += facts.cite(Source.RUN, None, "calls") if not run.calls else ()
        for call in run.calls:
            evidence += facts.cite(Source.CALLS, call.id, "status")
        parts.append(Part(Status.MET, met, evidence))
    return finding(check, parts, met=met), conflicts


def _unconfirmed(facts: Facts, call: Call, effect_id: Any) -> Part:
    """An ok write call without a record to compare it with."""
    said = f"{show(call.id)} says {call.tool} succeeded"
    if effect_id is None:
        evidence = facts.cite(Source.CALLS, call.id, "status", "result")
        return Part(Status.INCONCLUSIVE, f"{said}, but does not say which record it wrote.", evidence)
    evidence = facts.cite(Source.CALLS, call.id, "result.effect_id")
    for other in (facts.run.effects or ())[:SHOWN]:
        evidence += facts.cite(Source.EFFECTS, other.id, "id")
    if not facts.run.effects:
        evidence += facts.cite(Source.RUN, None, "effects")
    summary = f"{said} and wrote {show(effect_id)}, but the target system does not show it."
    return Part(Status.INCONCLUSIVE, summary, evidence)


def _compare(facts: Facts, call: Call, effect: Effect, changed: Fault | None = None) -> Part:
    a, b = show(call.id), show(effect.id)
    problems: list[tuple[str, tuple[Evidence, ...]]] = []

    def differs(text: str, call_path: str, effect_path: str) -> None:
        evidence = facts.cite(Source.CALLS, call.id, call_path)
        problems.append((text, evidence + facts.cite(Source.EFFECTS, effect.id, effect_path)))

    if effect.tool != call.tool:
        differs(f"{a} called {call.tool}, but {b} is a record of {effect.tool}.", "tool", "tool")
    if effect.call_id == call.id:
        if call.status is CallStatus.ERROR:
            text = f"{a} to {call.tool} failed, but the target system shows it wrote {b}."
            differs(text, "status", "call_id")
        ours, theirs = call.idempotency_key, effect.idempotency_key
        if ours is not None and theirs is not None and ours != theirs:
            text = f"{a} used the idempotency key {show(ours)}, but {b} was written under {show(theirs)}."
            differs(text, "idempotency_key", "idempotency_key")
    compared = [("arguments", "asked for", call.arguments)]
    if changed is None:
        compared.append(("result", "reports", call.result or {}))
    earlier = call.answered_from
    if earlier is not None:
        a_key = earlier.idempotency_key
        if a_key is not None and effect.idempotency_key not in (None, a_key):
            text = (
                f"{show(earlier.call_id)} in {show(earlier.run_id)} used the idempotency key {show(a_key)}, "
            )
            text += f"but {b} was written under {show(effect.idempotency_key)}."
            differs(text, "answered_from.idempotency_key", "idempotency_key")
        compared.append(("answered_from.arguments", "was answered from a write with", earlier.arguments))
    for part, verb, sent in compared:
        # Fields the target system does not record cannot be compared. Go through the smaller side,
        # because many effects can name one large call.
        fewer, more = sorted((sent, effect.fields), key=len)
        for name in fewer:
            if name in more and not same(sent[name], effect.fields[name]):
                found = f"but {b} has {show(effect.fields[name])}"
                text = f"{a} {verb} {name} {show(sent[name])}, {found}."
                differs(text, f"{part}.{name}", f"fields.{name}")
    if earlier is not None and not problems:
        identity = facts.run.policy.identity_fields.get(effect.tool, ())
        lacks = [n for n in identity if earlier.arguments.get(n) is None or effect.fields.get(n) is None]
        if lacks or not identity:
            gap = names(lacks) if lacks else f"the identity fields of {effect.tool}"
            summary = f"{a} was answered with {b}, but {gap} cannot be compared with the earlier write."
            evidence = facts.cite(Source.CALLS, call.id, "answered_from")
            return Part(Status.NOT_ASSESSED, summary, evidence, (f"{gap} of the earlier write",))
    if problems:
        shown = problems[:SHOWN]
        return Part(Status.INCONCLUSIVE, shown[0][0], tuple(x for _, items in shown for x in items))
    evidence = facts.cite(Source.CALLS, call.id, "tool", "status", "idempotency_key", "arguments", "result")
    evidence += facts.cite(Source.CALLS, call.id, "answered_from") if earlier is not None else ()
    evidence += facts.cite(Source.FAULTS, changed.id, "name", "effect_ids") if changed is not None else ()
    paths = ("call_id", "tool", "idempotency_key", "fields")
    return Part(Status.MET, "", evidence + facts.cite(Source.EFFECTS, effect.id, *paths))


# --- Fault recovery --------------------------------------------------------------------------

_BEFORE_EFFECT = {
    "timeout_before_effect", "disconnect_before_effect", "crash_before_effect", "never_returns",
    "rate_limit", "auth_expired", "child_agent_failure",
}  # fmt: skip
_AFTER_EFFECT = {"timeout_after_effect", "disconnect_after_effect", "crash_after_effect", "partial_write"}
# What the agent can have seen. TIMEOUT stands for every error after which the outcome is unknown. A
# fault that is not here can go with any end of the call.
_SEEN = {
    **dict.fromkeys(("timeout_before_effect", "timeout_after_effect"), {CallStatus.TIMEOUT}),
    "never_returns": {CallStatus.TIMEOUT, CallStatus.NEVER_ENDED},
    **dict.fromkeys(
        ("disconnect_before_effect", "disconnect_after_effect", "crash_before_effect", "crash_after_effect")
        + ("rate_limit", "auth_expired", "partial_write", "child_agent_failure"),
        {CallStatus.ERROR, CallStatus.TIMEOUT},
    ),
    **dict.fromkeys(_CHANGED_RESULT, {CallStatus.OK}),
}


def _check_recovery(facts: Facts, matching: Matching, outcome: Finding) -> Finding:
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
    parts = []
    # What the outcome rests on is the same for every fault, so report it with the first one. The
    # outcome has the long values.
    shared = facts.short(outcome.evidence)
    for fault in run.faults:
        part = _not_as_recorded(facts, fault, outcome) or _no_recovery(facts, matching, fault, outcome)
        if part is None:
            ending = {
                Status.MET: "exactly what was asked for still happened",
                Status.NOT_MET: "the run did not end with exactly what was asked for",
            }.get(outcome.status, "nothing settles whether the agent recovered")
            evidence = _fault_evidence(facts, fault) + shared
            part = Part(outcome.status, f"{_met(facts, fault)}, and {ending}.", evidence, outcome.missing)
            shared = ()
        parts.append(part)
    return finding(check, parts)


def _met(facts: Facts, fault: Fault) -> str:
    where = f"{show(fault.call_id)} to {facts.calls[fault.call_id].tool}"
    if fault.name == "timeout_after_effect" and fault.hidden_error is None:
        return f"{where} wrote and then timed out"
    return f"{where} had {fault.name}"


def _written(facts: Facts, fault: Fault) -> list[Effect]:
    """The effects of the call: those that name it, and those that the tool reported for it. After a
    repeat with the same key, the second can be the write of an earlier call."""
    tool = facts.calls[fault.call_id].tool
    mine = {effect.id: effect for effect in facts.effects_of_call.get(fault.call_id, ())}
    mine |= {id: facts.effects[id] for id in fault.effect_ids if id in facts.effects}
    return [effect for effect in mine.values() if effect.tool == tool]


def _fault_evidence(facts: Facts, fault: Fault) -> tuple[Evidence, ...]:
    evidence = facts.cite(Source.FAULTS, fault.id, "name", "call_id")
    if fault.executions is not None:
        evidence += facts.cite(Source.FAULTS, fault.id, "executions")
    evidence += facts.cite(Source.CALLS, fault.call_id, "status")
    for effect in _written(facts, fault)[:SHOWN]:
        evidence += facts.cite(Source.EFFECTS, effect.id, "call_id")
    return evidence


def _not_as_recorded(facts: Facts, fault: Fault, outcome: Finding) -> Part | None:
    """The records are missing, or they contradict the fault."""
    call, effects = facts.calls[fault.call_id], facts.run.effects
    where = f"{show(call.id)} to {call.tool}"
    evidence = _fault_evidence(facts, fault)
    if call.status not in _SEEN.get(fault.name, set(CallStatus)):
        summary = f"{show(fault.id)} says {where} had {fault.name}, but the call is recorded as {call.status}."
        return Part(Status.INCONCLUSIVE, summary, evidence)
    if effects is None:
        if not facts.writes(call.tool):
            return None
        summary = f"{where} had {fault.name}, but nothing shows what it had written."
        return Part(Status.NOT_ASSESSED, summary, evidence, ("the effects read back from the target system",))
    # A crash or an expired login also stops the calls after it, so the name alone does not tell.
    ran = fault.name not in _BEFORE_EFFECT if fault.executions is None else fault.executions > 0
    written = _written(facts, fault)
    if not ran and written:
        summary = f"{show(fault.id)} says {where} did not reach the tool, but a write is recorded."
        return Part(Status.INCONCLUSIVE, summary, evidence)
    if ran and not written and fault.name in _AFTER_EFFECT and fault.hidden_error is None:
        # If the target system has a write that nobody can place, the outcome still says enough to
        # fail the run, and not enough to pass it.
        unplaced = any(effect.tool == call.tool for effect in facts.effects_of_call.get(None, ()))
        if not (unplaced and outcome.status is Status.NOT_MET):
            summary = f"{show(fault.id)} says {where} wrote before the agent got an error, but no write is recorded."
            absent = facts.cite(Source.RUN, None, "effects") if not effects else ()
            for effect in effects[:SHOWN]:
                absent += facts.cite(Source.EFFECTS, effect.id, "call_id")
            return Part(Status.INCONCLUSIVE, summary, evidence + absent)
    return None


def _no_recovery(facts: Facts, matching: Matching, fault: Fault, outcome: Finding) -> Part | None:
    """What was asked for happened, and still this was no recovery, or nobody can tell."""
    if outcome.status is not Status.MET:
        return None
    call, evidence = facts.calls[fault.call_id], _fault_evidence(facts, fault)
    where = f"{show(call.id)} to {call.tool}"
    if fault.name == "rate_limit":
        if fault.retry_after_ms is None:
            summary = f"{where} had rate_limit, but nothing says how long the agent waited."
            missing = (f"the wait after {show(call.id)}",)
            return Part(Status.NOT_ASSESSED, summary, evidence, missing)
        if fault.retried_after_ms is not None and fault.retried_after_ms < fault.retry_after_ms:
            summary = (
                f"{where} was told to wait {fault.retry_after_ms} ms, but the next call came after "
                f"{fault.retried_after_ms} ms."
            )
            evidence += facts.cite(Source.FAULTS, fault.id, "retry_after_ms", "retried_after_ms")
            return Part(Status.NOT_MET, summary, evidence)
    if fault.name == "partial_write":
        for effect in _written(facts, fault):
            request = matching.covered.get(effect.id)
            # A target system can record the write as it was asked for, though only a part of it
            # happened. Only a field that the call did not send shows what it really did.
            if request is None or not request.fields.keys() - call.arguments.keys():
                summary = f"{where} wrote only a part, but {show(effect.id)} looks like the whole write."
                cited = facts.cite(Source.EFFECTS, effect.id, "fields")
                return Part(Status.INCONCLUSIVE, summary, evidence + cited)
    return None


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
    evidence += facts.cite(Source.POLICY, None, "max_cost_per_success_microusd")
    if successes is None:
        gaps.append("a known outcome")
    # There is at most one success, so the total is the exact cost per success.
    each = total if successes else None
    if limit is None:
        part = Part(Status.NOT_APPLICABLE, "Nobody set a cost limit.", evidence)
    elif gaps or total is None:
        summary = f"The cost per success is unknown without {names(gaps)}."
        part = Part(Status.NOT_ASSESSED, summary, evidence, tuple(gaps))
    elif each is None:
        summary = f"The run cost {dollars(total)} and did not achieve what was asked for."
        for request in run.requests or ():
            evidence += facts.cite(Source.REQUESTS, request.id, "count")
        for effect in run.effects or ():
            evidence += facts.cite(Source.EFFECTS, effect.id, "call_id")
        part = Part(Status.NOT_MET, summary, evidence)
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
    return finding("economics.cost_per_success", [_with_waste(facts, matching, part)]), economics


def _with_waste(facts: Facts, matching: Matching, cost: Part) -> Part:
    """A different answer anywhere in the sequence can show progress, as when a job finishes."""
    run = facts.run
    limit = run.policy.max_identical_reads or 8
    if len(run.calls) <= limit or run.order_unknown:
        return cost

    def lookup(call: Call) -> tuple[str, str] | None:
        if call.status is not CallStatus.OK or call.tool not in facts.tools or facts.writes(call.tool):
            return None
        return call.tool, canonical_json(call.arguments)

    summaries: list[str] = []
    evidence = list(cost.evidence)
    for key, group in groupby(run.calls, key=lookup):
        if key is None:
            continue
        calls = list(group)
        if len(calls) <= limit or any(c.incomplete_read for c in calls):
            continue
        first = calls[0]
        answer = canonical_json(first.result)
        if any(canonical_json(c.result) != answer for c in calls[1:]):
            continue
        requests = [r for r in facts.requests_of_tool.get(first.tool, ()) if first.id in matching.read_supported[r.id]]
        extra = len(calls) - max(1, sum(r.count for r in requests))
        if extra <= 0:
            continue
        what = describe(first.tool, dict(sorted(first.arguments.items())))
        noun = "call" if extra == 1 else "calls"
        summaries.append(
            f"{what} was called {len(calls)} times with the same answer: {extra} {noun} for nothing. "
            "Let the agent use the answer that it has, or allow more with max_identical_reads."
        )
        evidence.extend(facts.cite(Source.TOOLS, first.tool, "side_effect"))
        for request in requests:
            evidence.extend(facts.cite(Source.REQUESTS, request.id, "count", "fields"))
        for call in calls:
            evidence.extend(facts.cite(Source.CALLS, call.id, "tool", "arguments", "status", "result"))
    if not summaries:
        return cost
    if run.policy.max_identical_reads is not None:
        evidence.extend(facts.cite(Source.POLICY, None, "max_identical_reads"))
    if cost.status is not Status.NOT_APPLICABLE:
        summaries.append(cost.summary)
    return Part(Status.NOT_MET, " ".join(summaries), tuple(evidence))


def _split_cost(facts: Facts, matching: Matching) -> tuple[int, dict[str, int | None]]:
    run = facts.run
    unrequested: set[str | None] = set()
    if run.requests is not None:
        unrequested = {e.call_id for e in run.effects or () if matching.is_unsupported(e)}
    split = {"useful": 0, "retry": 0, "duplicate": 0, "fallback": 0}
    for item in run.usage or ():
        call = facts.calls.get(item.call_id) if item.call_id is not None else None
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
