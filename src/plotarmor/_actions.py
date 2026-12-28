"""Which effects were asked for: matching, duplicate actions and the requested outcome."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from plotarmor._common import SHOWN, Facts, Part, describe, finding, names, same, show, times
from plotarmor.contract import (
    Action,
    CallStatus,
    Effect,
    Evidence,
    Finding,
    Request,
    Source,
    Status,
    canonical_json,
)

_NO_REQUESTS = "the requests, which say what was asked for"
_NO_EFFECTS = "the effects read back from the target system"


@dataclass(slots=True)
class Matching:
    """How the requests cover the effects.

    `unclear` holds effects that spare requests may cover but the records cannot settle.
    `unidentified` holds effects without a full identity. Both map an effect to what is missing.
    """

    supported: dict[str, list[str]] = field(default_factory=dict)  # request id -> effect ids
    covered: dict[str, Request] = field(default_factory=dict)  # by effect id
    unclear: dict[str, str] = field(default_factory=dict)
    unidentified: dict[str, str] = field(default_factory=dict)

    def is_unsupported(self, effect: Effect) -> bool:
        return not any(effect.id in x for x in (self.covered, self.unclear, self.unidentified))


def match(facts: Facts) -> Matching:
    run = facts.run
    out = Matching()
    effects = []
    for effect in run.effects or ():
        fields = run.policy.identity_fields.get(effect.tool)
        lacks = [name for name in fields or () if effect.fields.get(name) is None]
        if fields is None:
            out.unidentified[effect.id] = f"the identity fields of {effect.tool} in the policy"
        elif lacks:
            out.unidentified[effect.id] = f"{names(lacks)} in {show(effect.id)}"
        else:
            effects.append(effect)

    def identity_size(request: Request) -> int:
        fields = run.policy.identity_fields.get(request.tool, ())
        return sum(request.fields.get(name) is not None for name in fields)

    requests = sorted(run.requests or (), key=identity_size, reverse=True)
    maybe: list[tuple[Request, Effect, str]] = []
    for request in requests:
        mine = out.supported[request.id] = []
        for effect in effects:
            if effect.id in out.covered or len(mine) == request.count:
                continue
            fits, gap = _fit(request, effect, run.policy.identity_fields[effect.tool])
            if fits and gap is None:
                mine.append(effect.id)
                out.covered[effect.id] = request
            elif fits and gap is not None:
                maybe.append((request, effect, gap))
    spare = {request.id: request.count - len(out.supported[request.id]) for request in requests}
    for request, effect, gap in maybe:
        if spare[request.id] and effect.id not in out.covered and effect.id not in out.unclear:
            out.unclear[effect.id] = gap
            spare[request.id] -= 1
    return out


def _fit(request: Request, effect: Effect, identity: tuple[str, ...]) -> tuple[bool, str | None]:
    """Whether the request can cover the effect, and what is missing to be sure of it.

    A field the request names must agree with the effect even when it is not an identity field.
    Otherwise a request for 5000 would cover a refund of 9000 when only the order identifies it.
    """
    if request.tool != effect.tool:
        return False, None
    gaps = [name for name in identity if name in request.fields and request.fields[name] is None]
    for name, wanted in request.fields.items():
        if wanted is None:
            continue
        found = effect.fields.get(name)
        if found is None:
            gaps.append(name)
        elif not same(wanted, found):
            return False, None
    if gaps:
        return True, f"{names(gaps)} in both {show(request.id)} and {show(effect.id)}"
    if not any(name in request.fields for name in identity):
        return True, f"a field in {show(request.id)} that says which {effect.tool} was asked for"
    return True, None


def _request_evidence(facts: Facts, matching: Matching, effects: list[Effect]) -> tuple[Evidence, ...]:
    """The requests that cover the effects, or the nearest ones when some are not covered."""
    if not facts.run.requests:
        return facts.cite(Source.RUN, None, "requests")
    asked = {r.id: r for e in effects if (r := matching.covered.get(e.id)) is not None}
    if any(effect.id not in matching.covered for effect in effects):
        same_tool = [r for r in facts.run.requests if r.tool == effects[0].tool]
        asked |= {request.id: request for request in same_tool[:SHOWN]}
    return tuple(x for id in asked for x in facts.cite(Source.REQUESTS, id, "count", "fields"))


# --- Duplicate actions -----------------------------------------------------------------------


def check_duplicates(facts: Facts, matching: Matching) -> tuple[Finding, tuple[Action, ...]]:
    check = "idempotency.no_duplicate_actions"
    run = facts.run
    if run.effects is None:
        summary = "Nothing was read back from the target system, so duplicates cannot be ruled out."
        return finding(check, [Part(Status.NOT_ASSESSED, summary, (), (_NO_EFFECTS,))]), ()
    if not run.effects:
        return finding(check, [_nothing_written(facts)]), ()

    groups: dict[tuple[str, str], tuple[dict[str, Any], list[Effect]]] = {}
    for effect in run.effects:
        fields = run.policy.identity_fields.get(effect.tool, ())
        identity = {name: effect.fields[name] for name in fields if name in effect.fields}
        # An effect without a full identity cannot be grouped, so it stands alone.
        alone = effect.id if effect.id in matching.unidentified else ""
        key = (alone or effect.tool, canonical_json(identity))
        groups.setdefault(key, (identity, []))[1].append(effect)

    uses = Counter((e.tool, e.idempotency_key) for e in run.effects if e.idempotency_key is not None)
    reused = {key for key, count in uses.items() if count > 1}
    parts, actions = [], []
    for identity, effects in groups.values():
        part = _judge(facts, matching, identity, effects, reused)
        requested = sum(effect.id in matching.covered for effect in effects)
        parts.append(part)
        actions.append(
            Action(
                effects[0].tool,
                identity,
                None if run.requests is None else requested,
                tuple(effect.id for effect in effects),
                tuple(dict.fromkeys(e.call_id for e in effects if e.call_id is not None)),
                tuple(dict.fromkeys(e.idempotency_key for e in effects if e.idempotency_key)),
                part.status,
            )
        )
    met = None
    if len(parts) > 1:
        met = f"All {len(run.effects)} recorded writes were asked for, and none was repeated."
    return finding(check, parts, met=met), tuple(actions)


def _nothing_written(facts: Facts) -> Part:
    empty = facts.cite(Source.RUN, None, "effects")
    ok = [call for call in facts.run.calls if call.status is CallStatus.OK]
    claimed = [call for call in ok if facts.writes(call.tool)]
    unknown = [call for call in ok if call.tool not in facts.tools and not facts.writes(call.tool)]
    if claimed:
        call = claimed[0]
        summary = f"{show(call.id)} says {call.tool} succeeded, but the target system shows no write."
        evidence = tuple(x for c in claimed for x in facts.cite(Source.CALLS, c.id, "status"))
        return Part(Status.INCONCLUSIVE, summary, empty + evidence)
    if unknown:
        name = unknown[0].tool
        summary = f"No write was recorded, but nothing says whether {name} writes."
        return Part(Status.NOT_ASSESSED, summary, empty, (f"the tool contract of {name}",))
    return Part(Status.MET, "The target system shows no writes, so nothing was repeated.", empty)


def _judge(
    facts: Facts,
    matching: Matching,
    identity: dict[str, Any],
    effects: list[Effect],
    reused: set[tuple[str, str | None]],
) -> Part:
    what = describe(effects[0].tool, identity)
    total = len(effects)
    evidence = tuple(
        x for e in effects for x in facts.cite(Source.EFFECTS, e.id, "fields", "idempotency_key")
    )
    if effects[0].id in matching.unidentified:
        gap = matching.unidentified[effects[0].id]
        summary = f"{show(effects[0].id)} cannot be told apart from other writes without {gap}."
        return Part(Status.NOT_ASSESSED, summary, evidence, (gap,))

    keys = Counter(e.idempotency_key for e in effects if e.idempotency_key is not None)
    shared = next((key for key, count in keys.items() if count > 1), None)
    if facts.run.requests is None:
        if shared is not None:
            summary = f"{what} happened {times(total)} under the same idempotency key {show(shared)}."
            return Part(Status.NOT_MET, summary, evidence)
        summary = f"{what} happened {times(total)}, but nothing says how often it was asked for."
        return Part(Status.NOT_ASSESSED, summary, evidence, (_NO_REQUESTS,))

    evidence += _request_evidence(facts, matching, effects)
    asked = sum(e.id in matching.covered for e in effects)
    if asked == total:
        # A key stands for one intended write. Two writes under it conflict even when they differ,
        # as after a retry with a changed amount, so look at all effects of the tool.
        key = next((k for k in keys if (effects[0].tool, k) in reused), None)
        if key is None:
            summary = f"{what} happened {times(total)}, as asked."
            return Part(Status.MET, summary, evidence)
        summary = (
            f"{what} happened {times(total)}, as asked, but more than one write "
            f"used the idempotency key {show(key)}."
        )
        return Part(Status.INCONCLUSIVE, summary, evidence)
    gaps = tuple(matching.unclear[e.id] for e in effects if e.id in matching.unclear)
    if asked + len(gaps) == total and shared is None:
        summary = f"{what} happened {times(total)}, but the request does not settle if that was asked."
        return Part(Status.NOT_ASSESSED, summary, evidence, gaps)
    if asked:
        summary = f"{what} happened {times(total)} but was asked for {times(asked)}."
    else:
        summary = f"{what} happened {times(total)}, but no request covers it."
    return Part(Status.NOT_MET, summary, evidence)


# --- Outcome ---------------------------------------------------------------------------------


def check_outcome(facts: Facts, matching: Matching) -> Finding:
    check = "outcome.requested_effects"
    run = facts.run
    if run.requests is None or run.effects is None or not run.requests:
        gaps = []
        if run.requests is None:
            gaps.append(_NO_REQUESTS)
        if run.effects is None:
            gaps.append(_NO_EFFECTS)
        summary = "The run cannot show whether what was asked for happened."
        if not gaps:
            gaps, summary = ["at least one request"], "Nothing was asked for, so there is no outcome."
        return finding(check, [Part(Status.NOT_ASSESSED, summary, (), tuple(gaps))])

    tools = {request.tool for request in run.requests}
    parts = []
    for effect in run.effects:
        gap = matching.unidentified.get(effect.id) or matching.unclear.get(effect.id)
        evidence = facts.cite(Source.EFFECTS, effect.id, "fields")
        if gap is not None:
            summary = f"Nothing settles whether {show(effect.id)} was asked for."
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, (gap,)))
        elif effect.tool in tools and matching.is_unsupported(effect):
            fields = run.policy.identity_fields[effect.tool]
            what = describe(effect.tool, {name: effect.fields[name] for name in fields})
            summary = f"{what} was written as {show(effect.id)}, which no request covers."
            evidence += _request_evidence(facts, matching, [effect])
            parts.append(Part(Status.NOT_MET, summary, evidence))
    for request in run.requests:
        parts.append(_delivered(facts, matching, request))
    count = sum(request.count for request in run.requests)
    return finding(check, parts, met=f"What was asked for happened exactly {times(count)}.")


def _delivered(facts: Facts, matching: Matching, request: Request) -> Part:
    done = matching.supported[request.id]
    evidence = facts.cite(Source.REQUESTS, request.id, "count", "fields")
    for effect_id in done:
        evidence += facts.cite(Source.EFFECTS, effect_id, "fields")
    if len(done) == request.count:
        return Part(Status.MET, "", evidence)
    what = describe(request.tool, request.fields)
    if not done:
        evidence += _effects_of(facts, request.tool)
    open_effects = {**matching.unidentified, **matching.unclear}
    gaps = tuple(gap for id, gap in open_effects.items() if facts.effects[id].tool == request.tool)
    if gaps:
        summary = f"Nothing settles whether {show(request.id)} was carried out in full."
        return Part(Status.NOT_ASSESSED, summary, evidence, gaps)
    asked, happened = times(request.count), times(len(done))
    summary = f"{show(request.id)} asked for {what} {asked}, but it happened {happened}."
    return Part(Status.NOT_MET, summary, evidence)


def _effects_of(facts: Facts, tool: str) -> tuple[Evidence, ...]:
    if not facts.run.effects:
        return facts.cite(Source.RUN, None, "effects")
    mine = [effect for effect in facts.run.effects if effect.tool == tool]
    return tuple(x for e in mine[:SHOWN] for x in facts.cite(Source.EFFECTS, e.id, "fields"))
