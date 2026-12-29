"""Which effects were asked for: matching, duplicate actions and the requested outcome."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import islice
from typing import Any

from plotarmor._common import (
    SHOWN,
    Facts,
    Index,
    Part,
    describe,
    finding,
    names,
    positions,
    same,
    show,
    times,
)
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


_ADDRESS = re.compile(r"[^\s<>,;:\"'()]+@[^\s<>,;:\"'()]+")
_AT = re.compile(r"\s*@\s*")
_THOUSANDS = re.compile(r"(?<=\d)[ ,.\u00a0](?=\d{3}(?!\d))")
_NUMBER_WORDS = (
    "zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
    "|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion"
)
_NUMBER = re.compile(rf"\d+|\b(?:{_NUMBER_WORDS})\b")
_NAMED = re.compile(r"\b([^\W\d_]+)[-_]([^\W_]+(?:[-_][^\W_]+)*)")  # order-alpha, ticket_b, but also follow-up


def _worded_match(requested: Any, written: Any) -> bool:
    """Other words for the same thing. An address, a number or an id is no matter of words: the addresses must be
    the same, and numbers may be left out or added, but none may be replaced and none may change places, and
    order-alpha may not become order-beta. What this cannot see in a text stays a difference in words: open, shown to the owner, never PASS."""
    if same(requested, written):
        return True
    if not isinstance(requested, str) or not isinstance(written, str):
        return False
    asked, wrote = (_AT.sub("@", unicodedata.normalize("NFKC", text).lower()) for text in (requested, written))
    if _addresses(asked) != _addresses(wrote):
        return False
    asked, wrote = (_THOUSANDS.sub("", _ADDRESS.sub(" ", text)) for text in (asked, wrote))
    if not _has_words(asked) or not _has_words(wrote):
        return False
    if any(
        name == other and end != wrote_end and (other, wrote_end) not in _NAMED.findall(asked)
        for name, end in set(_NAMED.findall(asked)) - set(_NAMED.findall(wrote))
        for other, wrote_end in _NAMED.findall(wrote)
    ):
        return False
    one, two = _NUMBER.findall(asked), _NUMBER.findall(wrote)
    return _in_order(one, two) or _in_order(two, one)


def _addresses(text: str) -> set[str]:
    return {found.strip(".") for found in _ADDRESS.findall(text)}


def _in_order(some: list[str], among: list[str]) -> bool:
    rest = iter(among)
    return all(item in rest for item in some)


def _has_words(text: str) -> bool:
    """Whether words are left when the numbers and ids are gone."""
    return any(
        any(char.isalpha() for char in part) and not re.search(r"\d", part) and not _NAMED.search(part) for part in text.split()
    )


def _worded_mask(
    effects: list[Effect], candidates: int, request: Request, fields: tuple[str, ...]
) -> int:
    matched = 0
    for position in positions(candidates):
        effect = effects[position]
        if all(
            name not in request.fields
            or name not in effect.fields
            or _worded_match(request.fields[name], effect.fields[name])
            for name in fields
        ):
            matched |= 1 << position
    return matched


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
    worded_different: dict[str, tuple[str, ...]] = field(default_factory=dict)
    read_supported: dict[str, list[str]] = field(default_factory=dict)
    read_unknown: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def is_unsupported(self, effect: Effect) -> bool:
        return not any(effect.id in x for x in (self.covered, self.unclear, self.unidentified))


def match(facts: Facts) -> Matching:
    run = facts.run
    out = Matching()
    effects = run.effects or ()
    index = Index()
    free = 0  # effects that no request covers yet
    for i, effect in enumerate(effects):
        identity = run.policy.identity_fields.get(effect.tool)
        source_call = facts.calls.get(effect.call_id) if effect.call_id is not None else None
        linked_call = next(
            (
                candidate
                for candidate in facts.run.calls
                if candidate.answered_from is not None
                and isinstance(candidate.result, Mapping)
                and candidate.result.get("effect_id") == effect.id
            ),
            None,
        )
        call_arguments = (
            linked_call.answered_from.arguments
            if linked_call is not None and linked_call.answered_from is not None
            else source_call.arguments if source_call is not None else {}
        )
        tool = facts.tools.get(effect.tool)
        required_identity = tuple(
            name for name in identity or () if tool is None or name in tool.required_fields
        )
        known_call = source_call is not None or linked_call is not None
        if identity is None or not all(
            effect.fields.get(name) is not None and (not known_call or call_arguments.get(name) is not None)
            for name in required_identity
        ):
            out.unidentified[effect.id] = (
                f"the identity fields of {effect.tool} in the policy" if identity is None
                else f"{names(identity)} in {show(effect.id)}"
            )
        else:
            index.add(i, effect.tool, effect.fields)
            if facts.status_state(effect.tool, effect.fields) != "failed":
                free |= 1 << i

    # A field with null says no more than one that is left out.
    asked = {r.id: {k: v for k, v in r.fields.items() if v is not None} for r in run.requests or ()}
    worded = run.policy.worded_by_agent or {}

    def most_fields_first(request: Request) -> tuple[int, str, str]:
        # The rest of the key makes the result independent of the order of the requests.
        return -len(asked[request.id]), canonical_json(asked[request.id]), request.id

    open_requests: list[tuple[Request, tuple[str, ...], int, tuple[str, ...]]] = []
    ordered = sorted(run.requests or (), key=most_fields_first)

    # First use requests whose words fit exactly. A later wildcard request cannot take an effect
    # that an exact request names.
    for request in ordered:
        identity = run.policy.identity_fields.get(request.tool, ())
        tool = facts.tools.get(request.tool)
        required_identity = tuple(
            name for name in identity if tool is None or name in tool.required_fields
        )
        lacks = tuple(name for name in required_identity if name not in asked[request.id])
        equal, _, unknown = index.compare(request.tool, asked[request.id])
        if lacks:
            equal, unknown = 0, equal | unknown
        mine = out.supported[request.id] = []
        for i in islice(positions(equal & free), request.count):
            mine.append(effects[i].id)
            out.covered[effects[i].id] = request
            free &= ~(1 << i)
        open_requests.append((request, lacks, unknown, tuple(worded.get(request.tool, ()))))

    # Then let the named free-text fields vary. The field must still be present in the effect, so the
    # finding can show both texts.
    for index_, (request, lacks, exact_unknown, worded_fields) in enumerate(open_requests):
        unknown = exact_unknown
        if worded_fields:
            equal, different, unknown = index.compare(
                request.tool, asked[request.id], ignored=worded_fields
            )
            equal_worded = _worded_mask(effects, equal, request, worded_fields)
            different |= equal & ~equal_worded
            equal = equal_worded
            if lacks:
                equal, unknown = 0, equal | unknown
            for i in islice(positions(equal & free), request.count - len(out.supported[request.id])):
                out.supported[request.id].append(effects[i].id)
                out.covered[effects[i].id] = request
                free &= ~(1 << i)
        open_requests[index_] = (request, lacks, unknown, worded_fields)

    for request, lacks, unknown, _ in open_requests:
        spare = request.count - len(out.supported[request.id])
        for i in islice(positions(unknown & free), spare):
            effect = effects[i]
            absent = [name for name in asked[request.id] if effect.fields.get(name) is None]
            where = request.id if lacks else effect.id
            out.unclear[effect.id] = f"{names(lacks or absent)} in {show(where)}"
            free &= ~(1 << i)
    for effect_id, request in out.covered.items():
        effect = facts.effects[effect_id]
        different = tuple(
            name
            for name in (run.policy.worded_by_agent or {}).get(effect.tool, ())
            if name in request.fields
            and name in effect.fields
            and not same(request.fields[name], effect.fields[name])
        )
        if different:
            out.worded_different[effect_id] = different
    for request in run.requests or ():
        out.read_supported[request.id] = []
        tool = facts.tools.get(request.tool)
        if tool is None:
            calls = tuple(call.id for call in facts.run.calls if call.tool == request.tool)
            if calls:
                out.read_unknown[request.id] = calls
            continue
        if tool.side_effect.value != "read":
            continue
        unknown: list[str] = []
        for call in facts.run.calls:
            if call.tool != request.tool or any(
                name not in call.arguments or not same(call.arguments[name], value)
                for name, value in request.fields.items()
            ):
                continue
            changed = any(
                fault.call_id == call.id
                and fault.name in {"malformed_json", "missing_fields", "stale_result", "out_of_order"}
                for fault in facts.run.faults or ()
            )
            if changed:
                unknown.append(call.id)
            elif call.status is CallStatus.OK and call.result is not None:
                out.read_supported[request.id].append(call.id)
            elif call.status in (CallStatus.TIMEOUT, CallStatus.NEVER_ENDED):
                unknown.append(call.id)
            elif call.status is CallStatus.OK:
                unknown.append(call.id)
        if unknown:
            out.read_unknown[request.id] = tuple(unknown)
    return out


def _request_evidence(facts: Facts, matching: Matching, effects: list[Effect]) -> tuple[Evidence, ...]:
    """The requests that cover the effects, or the nearest ones when some are not covered."""
    if not facts.run.requests:
        return facts.cite(Source.RUN, None, "requests")
    asked = {r.id: r for e in effects if (r := matching.covered.get(e.id)) is not None}
    if any(effect.id not in matching.covered for effect in effects):
        same_tool = facts.requests_of_tool.get(effects[0].tool, [])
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
    effects = [effect for effect in run.effects if facts.status_state(effect.tool, effect.fields) != "failed"]
    if not effects:
        evidence = tuple(x for effect in run.effects for x in facts.cite(Source.EFFECTS, effect.id, "fields"))
        return finding(check, [Part(Status.MET, "The target system shows no writes, so nothing was repeated.", evidence)]), ()

    groups: dict[tuple[str, str], tuple[dict[str, Any], list[Effect]]] = {}
    for effect in effects:
        fields = run.policy.identity_fields.get(effect.tool, ())
        identity = {name: effect.fields[name] for name in fields if name in effect.fields}
        # An effect without a full identity cannot be grouped, so it stands alone.
        alone = effect.id if effect.id in matching.unidentified else ""
        key = (alone or effect.tool, canonical_json(identity))
        groups.setdefault(key, (identity, []))[1].append(effect)

    uses = Counter((e.tool, key) for e in effects if (key := facts.key_of(e)) is not None)
    reused = {key for key, count in uses.items() if count > 1}
    parts, actions = [], []
    for identity, group in groups.values():
        # The effects that were asked for come first, so a reader can tell which ones were not.
        effects = sorted(group, key=lambda effect: effect.id not in matching.covered)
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
                tuple(dict.fromkeys(key for e in effects if (key := facts.key_of(e)) is not None)),
                part.status,
            )
        )
    met = None
    if len(parts) > 1:
        met = f"All {len(effects)} recorded writes were asked for, and none was repeated."
    return finding(check, parts, met=met), tuple(actions)


def _nothing_written(facts: Facts) -> Part:
    empty = facts.cite(Source.RUN, None, "effects")
    ok = [call for call in facts.run.calls if call.status is CallStatus.OK]
    claimed = [
        call for call in ok
        if facts.writes(call.tool) and facts.status_state(call.tool, call.result or {}) != "failed"
    ]
    failed = [
        call for call in ok
        if facts.writes(call.tool) and facts.status_state(call.tool, call.result or {}) == "failed"
    ]
    unknown_status = [
        call for call in ok
        if facts.writes(call.tool) and facts.status_state(call.tool, call.result or {}) == "unknown"
    ]
    unknown = [call for call in ok if call.tool not in facts.tools and not facts.writes(call.tool)]
    if failed and not claimed and not unknown_status:
        evidence = empty + tuple(x for call in failed for x in facts.cite(Source.CALLS, call.id, "result"))
        return Part(Status.MET, "The tool records say that no write happened, so nothing was repeated.", evidence)
    if unknown_status:
        call = unknown_status[0]
        detail = facts.status_detail(call.tool)
        field = detail[0] if detail else "status"
        summary = f"{show(call.id)} has an unknown {field} value, so duplicates cannot be ruled out."
        evidence = empty + facts.cite(Source.CALLS, call.id, "result")
        return Part(Status.INCONCLUSIVE, summary, evidence)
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


def _status_part(facts: Facts, effect: Effect, *, legacy: bool = False) -> Part:
    if legacy:
        field = facts.legacy_failed(effect.tool, effect.fields) or "status"
        summary = (
            f"The record {show(effect.id)} says {field} failed, but {effect.tool} does not declare which "
            "status values mean done."
        )
        missing = (f"the status declaration of {effect.tool}",)
        return Part(Status.NOT_ASSESSED, summary, facts.cite(Source.EFFECTS, effect.id, "fields"), missing)
    detail = facts.status_detail(effect.tool)
    field = detail[0] if detail else "status"
    value = effect.fields.get(field)
    summary = f"The record {show(effect.id)} has {field} {show(value)}, which is neither declared done nor failed."
    return Part(Status.INCONCLUSIVE, summary, facts.cite(Source.EFFECTS, effect.id, "fields"))


def _worded_details(facts: Facts, matching: Matching, effects: list[Effect]) -> tuple[tuple[str, Any, Any], ...]:
    details: list[tuple[str, Any, Any]] = []
    fields = facts.run.policy.worded_by_agent or {}
    for effect in effects:
        request = matching.covered.get(effect.id)
        if request is None:
            continue
        for name in fields.get(effect.tool, ()):
            if name in request.fields and name in effect.fields and not same(request.fields[name], effect.fields[name]):
                item = (name, request.fields[name], effect.fields[name])
                if item not in details:
                    details.append(item)
    return tuple(details)


def _worded_text(facts: Facts, matching: Matching, effects: list[Effect]) -> str:
    details = _worded_details(facts, matching, effects)
    if not details:
        return ""
    labels = tuple(dict.fromkeys(name for name, _, _ in details))
    verb = "was" if len(labels) == 1 else "were"
    pairs = "; ".join(
        f'{name} "{show(asked)}" became "{show(written)}"' for name, asked, written in details
    )
    return f" {names(labels)} {verb} worded by the agent: {pairs}."


def _worded_unclear(facts: Facts, matching: Matching, effect: Effect) -> str:
    details = _worded_details(facts, matching, [effect])
    if not details:
        return ""
    labels = names(tuple(dict.fromkeys(name for name, _, _ in details)))
    pairs = "; ".join(
        f'{name}: asked "{show(asked)}", written "{show(written)}"'
        for name, asked, written in details
    )
    return f"The agent chose the words of {labels}: {pairs}. Nobody has compared what they mean."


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
    for effect in effects:
        if effect.idempotency_key is None and effect.call_id is not None:
            evidence += facts.cite(Source.CALLS, effect.call_id, "idempotency_key")
    for effect in effects:
        state = facts.status_state(effect.tool, effect.fields)
        if state == "unknown":
            return _status_part(facts, effect)
    if effects[0].id in matching.unidentified:
        gap = matching.unidentified[effects[0].id]
        summary = f"{show(effects[0].id)} cannot be told apart from other writes without {gap}."
        return Part(Status.NOT_ASSESSED, summary, evidence, (gap,))

    keys = Counter(key for e in effects if (key := facts.key_of(e)) is not None)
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
            summary = f"{what} happened {times(total)}, as asked.{_worded_text(facts, matching, effects)}"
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
    if run.requests is None or run.effects is None:
        gaps = []
        if run.requests is None:
            gaps.append(_NO_REQUESTS)
        if run.effects is None:
            gaps.append(_NO_EFFECTS)
        summary = "The run cannot show whether what was asked for happened."
        return finding(check, [Part(Status.NOT_ASSESSED, summary, (), tuple(gaps))])
    if not run.requests:
        evidence = facts.cite(Source.RUN, None, "requests")
        if not run.effects:
            summary = "Nothing was asked for, and nothing happened."
            evidence += facts.cite(Source.RUN, None, "effects")
            return finding(check, [Part(Status.MET, summary, evidence)])
        for effect in run.effects:
            if facts.status_state(effect.tool, effect.fields) == "failed":
                continue
            if facts.status_state(effect.tool, effect.fields) == "unknown":
                return finding(check, [_status_part(facts, effect)])
            if facts.legacy_failed(effect.tool, effect.fields) is not None:
                return finding(check, [_status_part(facts, effect, legacy=True)])
        effective = [effect for effect in run.effects if facts.status_state(effect.tool, effect.fields) != "failed"]
        if not effective:
            summary = "Nothing was asked for, and no declared write happened."
            evidence += tuple(x for effect in run.effects for x in facts.cite(Source.EFFECTS, effect.id, "fields"))
            return finding(check, [Part(Status.MET, summary, evidence)])
        for effect in effective[:SHOWN]:
            evidence += facts.cite(Source.EFFECTS, effect.id, "id")
        summary = f"Nothing was asked for, but {show(effective[0].id)} was written."
        return finding(check, [Part(Status.NOT_ASSESSED, summary, evidence, ("at least one request",))])

    tools = {request.tool for request in run.requests}
    parts = []
    for effect in run.effects:
        state = facts.status_state(effect.tool, effect.fields)
        if state == "failed":
            continue
        if state == "unknown":
            parts.append(_status_part(facts, effect))
            continue
        if facts.legacy_failed(effect.tool, effect.fields) is not None:
            legacy = _status_part(facts, effect, legacy=True)
            if len(run.effects) > 1:
                parts.append(
                    Part(
                        Status.NOT_MET,
                        f"{legacy.summary} The record remains an extra write without this declaration.",
                        legacy.evidence,
                    )
                )
            else:
                parts.append(legacy)
            continue
        gap = matching.unidentified.get(effect.id) or matching.unclear.get(effect.id)
        evidence = facts.cite(Source.EFFECTS, effect.id, "fields")
        if gap is not None:
            summary = f"Nothing settles whether {show(effect.id)} was asked for."
            parts.append(Part(Status.NOT_ASSESSED, summary, evidence, (gap,)))
        elif effect.tool in tools and matching.is_unsupported(effect):
            fields = run.policy.identity_fields[effect.tool]
            what = describe(effect.tool, {name: effect.fields[name] for name in fields if name in effect.fields})
            summary = f"{what} was written as {show(effect.id)}, which no request covers."
            evidence += _request_evidence(facts, matching, [effect])
            parts.append(Part(Status.NOT_MET, summary, evidence))
    gaps_of_tool: dict[str, list[str]] = {}
    for effect_id, gap in {**matching.unidentified, **matching.unclear}.items():
        gaps_of_tool.setdefault(facts.effects[effect_id].tool, []).append(gap)
    for request in run.requests:
        gaps = tuple(gaps_of_tool.get(request.tool, ())[:SHOWN])
        if facts.tools.get(request.tool) is not None and facts.tools[request.tool].side_effect.value == "read":
            parts.append(_read_delivered(facts, matching, request))
        else:
            parts.append(_delivered(facts, matching, request, gaps))
    count = sum(request.count for request in run.requests)
    return finding(check, parts, met=f"What was asked for happened exactly {times(count)}.")


def _read_delivered(facts: Facts, matching: Matching, request: Request) -> Part:
    calls = matching.read_supported[request.id]
    evidence = facts.cite(Source.REQUESTS, request.id, "count", "fields")
    for call_id in calls[:SHOWN]:
        evidence += facts.cite(Source.CALLS, call_id, "tool", "status", "arguments", "result")
    if len(calls) >= request.count:
        summary = f"{show(request.id)} read {request.tool} with the requested arguments {times(len(calls))}, as asked."
        return Part(Status.MET, summary, evidence)
    unknown = matching.read_unknown.get(request.id, ())
    if unknown:
        evidence += tuple(
            x for call_id in unknown[:SHOWN] for x in facts.cite(Source.CALLS, call_id, "tool", "status", "arguments")
        )
        missing = (f"a successful answer to {show(request.id)}",)
        summary = f"{show(request.id)} asked for {request.tool}, but its answer is not known to have reached the agent."
        return Part(Status.NOT_ASSESSED, summary, evidence, missing)
    evidence += tuple(
        x for call in facts.run.calls if call.tool == request.tool for x in facts.cite(Source.CALLS, call.id, "tool", "status", "arguments")
    )
    happened = times(len(calls))
    asked = times(request.count)
    summary = f"{show(request.id)} asked for {request.tool} {asked}, but it was answered {happened}."
    return Part(Status.NOT_MET, summary, evidence)


def _delivered(facts: Facts, matching: Matching, request: Request, gaps: tuple[str, ...]) -> Part:
    found = matching.supported[request.id]
    unknown = [effect_id for effect_id in found if facts.status_state(facts.effects[effect_id].tool, facts.effects[effect_id].fields) == "unknown"]
    legacy = [effect_id for effect_id in found if facts.legacy_failed(facts.effects[effect_id].tool, facts.effects[effect_id].fields)]
    done = [effect_id for effect_id in found if effect_id not in {*unknown, *legacy}]
    evidence = facts.cite(Source.REQUESTS, request.id, "count", "fields")
    for effect_id in found:
        evidence += facts.cite(Source.EFFECTS, effect_id, "fields")
    if unknown:
        return _status_part(facts, facts.effects[unknown[0]])
    if legacy:
        return _status_part(facts, facts.effects[legacy[0]], legacy=True)
    if len(done) == request.count:
        mismatched = [facts.effects[effect_id] for effect_id in done if effect_id in matching.worded_different]
        if mismatched:
            effect = mismatched[0]
            identity = facts.run.policy.identity_fields.get(request.tool, ())
            what = describe(request.tool, {name: effect.fields[name] for name in identity if name in effect.fields})
            summary = f"{what} happened {times(len(done))}, as asked. {_worded_unclear(facts, matching, effect)}"
            return Part(Status.NOT_ASSESSED, summary, evidence, ("the meaning of the agent's chosen words",))
        return Part(Status.MET, "", evidence)
    what = describe(request.tool, request.fields)
    if not done:
        evidence += _effects_of(facts, request.tool)
    if gaps:
        summary = f"Nothing settles whether {show(request.id)} was carried out in full."
        return Part(Status.NOT_ASSESSED, summary, evidence, gaps)
    asked, happened = times(request.count), times(len(done))
    summary = f"{show(request.id)} asked for {what} {asked}, but it happened {happened}."
    return Part(Status.NOT_MET, summary, evidence)


def _effects_of(facts: Facts, tool: str) -> tuple[Evidence, ...]:
    if not facts.run.effects:
        return facts.cite(Source.RUN, None, "effects")
    mine = islice((effect for effect in facts.run.effects if effect.tool == tool), SHOWN)
    return tuple(x for e in mine for x in facts.cite(Source.EFFECTS, e.id, "fields"))
