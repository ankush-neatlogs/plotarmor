"""The check engine. The rules are in docs/contract.md.

`check_run` runs every check on one recorded run. ToolCert is in `_toolcert`, the claims are in
`_claims`, and matching, duplicate actions and the outcome are in `_actions`. The other checks are here.
"""

from __future__ import annotations

from typing import Any

from plotarmor import __version__
from plotarmor._actions import Matching, check_duplicates, check_outcome, match
from plotarmor._claims import check_claims
from plotarmor._common import (
    SHOWN,
    Conflict,
    Facts,
    Part,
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
    Finding,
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
    findings = check_tools(facts)
    duplicates, actions = check_duplicates(facts, matching)
    readback, conflicts = _check_readback(facts)
    claims, receipts = check_claims(facts, conflicts)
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
    linked = {
        call.result["effect_id"]
        for call in writes
        if call.answered_from is not None and call.result and isinstance(call.result.get("effect_id"), str)
    }
    for effect in run.effects:
        if effect.call_id is None and effect.id in linked:
            continue  # another run of the same work wrote it. The call that was answered is compared below
        if effect.call_id is None:
            summary = f"Nothing shows which call wrote {show(effect.id)}, or if this run did."
            evidence = facts.cite(Source.EFFECTS, effect.id, "call_id")
            missing = (f"the call that wrote {show(effect.id)}",)
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, missing))
        else:
            pairs[effect.call_id, effect.id] = (facts.calls[effect.call_id], effect)
    for call in writes:
        if call.status is not CallStatus.OK:
            continue
        effect_id = (call.result or {}).get("effect_id")
        reported = facts.effects.get(effect_id) if isinstance(effect_id, str) else None
        if reported is None:
            parts.append(_unconfirmed(facts, call, effect_id))
            conflicts.append(Conflict(call, None))
        else:
            pairs[call.id, reported.id] = (call, reported)
    for call, effect in pairs.values():
        part = _compare(facts, call, effect)
        parts.append(part)
        if part.status is Status.INCONCLUSIVE:
            conflicts.append(Conflict(call, effect))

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


def _compare(facts: Facts, call: Call, effect: Effect) -> Part:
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
    compared = [("arguments", "asked for", call.arguments), ("result", "reports", call.result or {})]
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
    paths = ("call_id", "tool", "idempotency_key", "fields")
    return Part(Status.MET, "", evidence + facts.cite(Source.EFFECTS, effect.id, *paths))


# --- Fault recovery --------------------------------------------------------------------------


_BEFORE_FAULTS = {
    "timeout_before_effect", "disconnect_before_effect", "crash_before_effect", "rate_limit",
    "auth_expired", "never_returns", "child_agent_failure",
}
_AFTER_EFFECT_FAULTS = {"timeout_after_effect", "disconnect_after_effect", "crash_after_effect", "partial_write"}
_RESULT_FAULTS = {
    "malformed_json", "missing_fields", "stale_result", "duplicate_delivery", "duplicate_result",
    "out_of_order", "slow",
}


def _recovery_outcome(outcome: Finding, where: str, evidence: tuple[Evidence, ...], shared: tuple[Evidence, ...]) -> Part:
    ending = {
        Status.MET: "exactly what was asked for still happened",
        Status.NOT_MET: "the run did not end with exactly what was asked for",
    }.get(outcome.status, "nothing settles whether the agent recovered")
    return Part(outcome.status, f"{where}, and {ending}.", evidence + shared, outcome.missing)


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
    parts = []
    shared = facts.short(outcome.evidence)
    for fault in run.faults:
        call = facts.calls[fault.call_id]
        evidence = facts.cite(Source.FAULTS, fault.id, "name", "call_id")
        evidence += facts.cite(Source.CALLS, call.id, "status")
        written = [e for e in facts.effects_of_call.get(call.id, ()) if e.tool == call.tool]
        for effect in written[:SHOWN]:
            evidence += facts.cite(Source.EFFECTS, effect.id, "call_id")
        where = f"{show(call.id)} to {call.tool}"

        if fault.name == "timeout_after_effect":
            if call.status is not CallStatus.TIMEOUT:
                summary = f"{show(fault.id)} says {where} timed out, but the call is recorded as {call.status}."
                parts.append(Part(Status.INCONCLUSIVE, summary, evidence))
            elif run.effects is None:
                summary = f"{where} timed out, but nothing shows whether it had already written."
                parts.append(Part(Status.NOT_ASSESSED, summary, evidence, ("the effects read back from the target system",)))
            elif not written:
                summary = f"{show(fault.id)} says {where} wrote before it timed out, but no write is recorded."
                absent = facts.cite(Source.RUN, None, "effects") if not run.effects else ()
                for effect in run.effects[:SHOWN]:
                    absent += facts.cite(Source.EFFECTS, effect.id, "call_id")
                parts.append(Part(Status.INCONCLUSIVE, summary, evidence + absent))
            else:
                parts.append(_recovery_outcome(outcome, f"{where} wrote and then timed out", evidence, shared))
                shared = ()
            continue

        expected = "ok" if fault.name in _RESULT_FAULTS else "error"
        if fault.name == "timeout_before_effect" or fault.name == "never_returns":
            expected = "timeout"
        if call.status.value != expected and not (fault.name == "never_returns" and call.status.value == "cancelled"):
            summary = f"{show(fault.id)} says {where} had {fault.name}, but the call is recorded as {call.status}."
            parts.append(Part(Status.INCONCLUSIVE, summary, evidence))
            continue
        if fault.name in _RESULT_FAULTS:
            parts.append(_recovery_outcome(outcome, f"{where} received {fault.name}", evidence, shared))
            shared = ()
            continue
        if facts.writes(call.tool) and run.effects is None:
            parts.append(Part(Status.NOT_ASSESSED, f"{where} had {fault.name}, but the effects were not read back.", evidence, ("the effects read back from the target system",)))
        elif written and fault.name in _BEFORE_FAULTS:
            parts.append(Part(Status.INCONCLUSIVE, f"{where} had {fault.name}, but a write is recorded.", evidence))
        elif fault.name in _AFTER_EFFECT_FAULTS and not written:
            parts.append(Part(Status.INCONCLUSIVE, f"{where} had {fault.name}, but no write is recorded.", evidence))
        else:
            parts.append(_recovery_outcome(outcome, f"{where} had {fault.name}", evidence, shared))
            shared = ()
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
    return finding("economics.cost_per_success", [part]), economics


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
