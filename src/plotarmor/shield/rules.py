"""The decisions of the Shield, without any I/O: the tables of docs/architecture.md, section 4.

The first two parts are for an ActionStore, so that two stores cannot decide differently. The rest is
for the layer.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import chain, combinations, islice, pairwise
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.interfaces import FoundEffect, FoundTotal, error_code
from plotarmor.schema import (
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ErrorMeaning,
    ExternalAction,
    Payload,
    PayloadState,
    Settlement,
    ToolDef,
    TotalMoved,
    TotalRead,
    sha256_of,
)
from plotarmor.schema.action import normal
from plotarmor.schema.base import copy_json
from plotarmor.schema.jsonschema import mismatches, unsupported

OPEN = (ActionState.CLAIMED, ActionState.UNCERTAIN)
TOTAL_SCHEMA = "plotarmor.total/v1"
_MOST_OPEN = 8  # writes on one total that are open at the same time. With more, it says nothing

# --- For a store: what a call may do -----------------------------------------------------------


def moved(time_ms: int, caller_now_ms: int, store_now_ms: int) -> int:
    """A time of the caller, by the clock of the store."""
    return max(0, store_now_ms + time_ms - caller_now_ms)


def on_store_clock(attempt: Attempt, caller_now_ms: int, store_now_ms: int) -> Attempt:
    return replace(
        attempt,
        at_ms=moved(attempt.at_ms, caller_now_ms, store_now_ms),
        settles_at_ms=moved(attempt.settles_at_ms, caller_now_ms, store_now_ms),
        total=None if attempt.total is None else replace(attempt.total, claimed_at_ms=store_now_ms),
    )


def decide(action: ExternalAction, attempt: Attempt, slots: Sequence[ActionRecord], now_ms: int) -> Claim:
    """The table of `ActionStore.claim`. All times are the store's, and `slots` are all slots of the
    action in order. For RUN, save `record` before you return the claim. Otherwise fill in `others`."""
    live = [slot for slot in slots if slot.state is not ActionState.FAILED]
    same = [slot for slot in live if slot.content_sha256 == action.content_sha256]
    permitted = not live or (len(live) < action.allowed and len(same) < action.allowed_same)
    if permitted:
        for slot in slots:
            if slot.state is ActionState.FAILED:
                again = _claimed(action, attempt, slot.slot, slot.attempt_number + 1)
                return Claim(ClaimOutcome.RUN, replace(again, settlements=slot.settlements), now_ms)
        return Claim(ClaimOutcome.RUN, _claimed(action, attempt, len(slots) + 1, 1), now_ms)
    for slot in same:
        if slot.state is ActionState.UNCERTAIN or (
            slot.state is ActionState.CLAIMED and slot.attempt.settles_at_ms <= now_ms
        ):
            return Claim(ClaimOutcome.RESOLVE, slot, now_ms)
    for slot in same:
        if slot.state is ActionState.CLAIMED:
            return Claim(ClaimOutcome.WAIT, slot, now_ms)
    if same:
        # The agent has not yet seen a result that a read-back found while another write was made.
        by_read_back = ConfirmedBy.READ_BACK
        last = max(same, key=lambda s: (s.confirmed_by is by_read_back, s.finished_at_ms or 0, s.slot))
        return Claim(ClaimOutcome.REPLAY, last, now_ms)
    return Claim(ClaimOutcome.CONFLICT, live[-1], now_ms)


def _claimed(action: ExternalAction, attempt: Attempt, slot: int, attempt_number: int) -> ActionRecord:
    return ActionRecord(
        org_id=action.org_id,
        project_id=action.project_id,
        action_key=action.key,
        slot=slot,
        attempt_number=attempt_number,
        state=ActionState.CLAIMED,
        tool=action.tool,
        content_sha256=action.content_sha256,
        attempt=attempt,
    )


# --- For a store: how an attempt ends or starts again ------------------------------------------


def check_open(record: ActionRecord) -> None:
    if record.state not in OPEN:
        raise ValueError(f"the write has ended: it is {record.state}")


def add_settlement(ended: ActionRecord, settlement: Settlement, now_ms: int) -> ActionRecord:
    """A person can look too early as well: a write that is still running may land after that."""
    left = ended.attempt.settles_at_ms - now_ms
    if left > 0:
        raise ValueError(f"The write may still be running. Look again in {left // 1000 + 1} seconds.")
    return replace(ended, settlements=(*ended.settlements, settlement))


def has_moved_on(stored: ActionRecord | None, record: ActionRecord) -> bool:
    return stored is None or (stored.state, stored.attempt_number) != (record.state, record.attempt_number)


def tried_again(record: ActionRecord, attempt: Attempt) -> ActionRecord:
    return replace(
        record,
        attempt_number=record.attempt_number + 1,
        state=ActionState.CLAIMED,
        attempt=attempt,
        finished_at_ms=None,
    )


def give_effect(ended: ActionRecord, others: Iterable[ActionRecord]) -> tuple[ActionRecord, ...]:
    """The slots to save so that `ended` has its effect and no effect has two slots. Empty if `ended`
    may not have it. `others` are the other slots with the same target."""
    has_one = ended.effect_id is not None
    holder = next((o for o in others if has_one and o.effect_id == ended.effect_id), None)
    if holder is None:
        return (ended,)
    if ended.confirmed_by is not ConfirmedBy.RESPONSE:
        return ()
    guessed_since = (holder.finished_at_ms or 0) >= ended.attempt.at_ms
    if holder.confirmed_by is not ConfirmedBy.READ_BACK or not guessed_since:
        # If it had this effect before we wrote, a system that uses its ids again has made ours.
        return (replace(ended, effect_id=None),)
    # The tool itself says whose effect it is. The read-back had to guess between equal ones.
    guessed = replace(
        holder,
        state=ActionState.UNCERTAIN,
        effect_id=None,
        extra_effect_ids=(),
        result=None,
        confirmed_by=None,
    )
    return (ended, guessed)


# --- Time --------------------------------------------------------------------------------------

# How long a write may take from its claim until it starts. The Shield checks this before it starts the
# write, and claims again if it took longer.
START_MS = 1_000
# How long the process may stand still between that check and the write.
PAUSE_MS = 1_000


def _settle_ms(tool: ToolDef) -> int:
    shown_by = tool.read_back or tool.total
    return shown_by.settle_ms if shown_by else 0


def _writing_ms(tool: ToolDef) -> int:
    if tool.timeout_ms is None:
        raise ValueError(f"{tool.name} has no timeout_ms")
    return PAUSE_MS + tool.timeout_ms + _settle_ms(tool)


def settles_at(tool: ToolDef, now_ms: int, start_ms: int) -> int:
    """For a write that is claimed now and starts within `start_ms`."""
    return now_ms + start_ms + _writing_ms(tool)


def may_start(tool: ToolDef, attempt: Attempt, now_ms: int) -> bool:
    """Whether a write that starts now is over when its claim says so."""
    return now_ms + _writing_ms(tool) <= attempt.settles_at_ms


def settles_after_end(tool: ToolDef, now_ms: int) -> int:
    """For a call that ended now without a clear answer. The target system may go on working until the
    timeout of the tool, also when the agent gave up long before, so the store never moves the settle
    time of the claim to earlier."""
    return now_ms + _settle_ms(tool)


# --- Reading back ------------------------------------------------------------------------------


def check_effects(action: ExternalAction, tool: ToolDef, answer: Any) -> tuple[FoundEffect, ...]:
    """Check what `read_back` returned. If one effect contradicts itself or is not what was asked for,
    the others and their number prove nothing either, so all of it is an error."""
    found: dict[str, FoundEffect] = {}
    for effect in answer:
        if not isinstance(effect, FoundEffect):
            raise TypeError(f"read_back must return FoundEffect items, not {type(effect).__name__}")
        if not isinstance(effect.effect_id, str) or not effect.effect_id.strip():
            raise ValueError("read_back returned an effect without an id")
        identity = _values(effect, action.identity)
        if identity is None or sha256_of(identity) != sha256_of(action.identity):
            raise ValueError("read_back returned an effect with another identity")
        if effect.effect_id in found:
            raise ValueError("read_back returned one effect twice")
        named = tool.effect_id_field is not None and effect.result is not None
        if named and _effect_id(effect.result, tool.effect_id_field) != effect.effect_id:
            raise ValueError("read_back returned an effect whose result names another one")
        found[effect.effect_id] = effect
    return tuple(found.values())


def _values(effect: FoundEffect, names: Iterable[str]) -> dict[str, Any] | None:
    """These fields of the effect, or None if one is missing or is not JSON."""
    try:
        return {name: normal(effect.fields[name]) for name in names}
    except (KeyError, ContractError):
        return None


def _has_content(action: ExternalAction, effect: FoundEffect, content_sha256: str) -> bool:
    """Whether a write with this content can have made the effect. A content field that the call left
    out was chosen by the tool, so it may have any value, but it must be there."""
    values = _values(effect, action.content)
    if values is None:
        return False
    if content_sha256 == action.content_sha256:
        given = {name: value for name, value in action.content.items() if value is not None}
        return sha256_of({name: values[name] for name in given}) == sha256_of(given)
    # Of an earlier call with other content only the hash is known. Try which fields it may have left out.
    left_out = chain.from_iterable(combinations(values, count) for count in range(len(values) + 1))
    return any(
        sha256_of(values | dict.fromkeys(names)) == content_sha256 for names in islice(left_out, 256)
    )


def _is_the_write(action: ExternalAction, tool: ToolDef, effect: FoundEffect, content_sha256: str) -> bool:
    """Whether the effect is the whole of a write with this content."""
    fits = effect.result is None or _fits(tool, effect.result)
    return fits and _has_content(action, effect, content_sha256)


class Meaning(StrEnum):
    HAPPENED = "happened"
    DID_NOT_HAPPEN = "did_not_happen"
    TOO_EARLY = "too_early"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Reading:
    """`effect` is the one to give to the slot, and `extra_effect_ids` are those that no slot explains.
    `settled_at_ms` is when a read can say more, by the clock of the store. `moved` is what a total says."""

    meaning: Meaning
    effect: FoundEffect | None = None
    extra_effect_ids: tuple[str, ...] = ()
    settled_at_ms: int = 0
    moved: TotalMoved | None = None


def meaning(
    action: ExternalAction,
    tool: ToolDef,
    claim: Claim,
    found: Sequence[FoundEffect] | None,
    read_at_ms: int,
) -> Reading:
    """What the effects in the target system say about the attempt in `claim.record`.

    The read started at `read_at_ms` by the clock of the store, and before the claim was made: only
    then does `claim.others` have the slot of every effect that was found. The attempt may be one with
    other content than `action`.
    """
    mine = claim.record
    known = mine.attempt.known_effect_ids
    if found is None:
        return Reading(Meaning.UNKNOWN)
    ids = {effect.effect_id for effect in found}
    for other in claim.others:
        # Which of several equal effects went to this slot was a guess, made with a newer read than this
        # one. The effect that it left for us may not be in this read, so read again.
        looked_up = other.confirmed_by is not ConfirmedBy.RESPONSE and other.effect_id in ids
        if looked_up and (other.finished_at_ms or 0) >= read_at_ms:
            return Reading(Meaning.TOO_EARLY, settled_at_ms=other.finished_at_ms or 0)
    for other in claim.others:
        # This effect was not there before our attempt, although the write that has its id had long ended.
        # So the system has started its ids again, and the effect is new. It can be ours.
        is_new = known is not None and other.effect_id in ids and other.effect_id not in known
        if is_new and (other.finished_at_ms or 0) + _settle_ms(tool) <= mine.attempt.at_ms:
            return Reading(Meaning.UNKNOWN)
    explained = {other.effect_id for other in claim.others} | set(known or ())
    left = [effect for effect in found if effect.effect_id not in explained]
    if left and known is None:
        return Reading(Meaning.UNKNOWN)

    # The slots that may have made one of these, and do not say which.
    unnamed = [o for o in claim.others if o.state is not ActionState.FAILED and o.effect_id is None]
    same = [effect for effect in left if _is_the_write(action, tool, effect, mine.content_sha256)]
    strange = _without_their_own(action, [effect for effect in left if effect not in same], unnamed)

    def until(slots: list[ActionRecord]) -> Reading | None:
        times = [slot.attempt.settles_at_ms for slot in slots]
        return (
            Reading(Meaning.TOO_EARLY, settled_at_ms=max(times))
            if max(times, default=0) > read_at_ms
            else None
        )

    if not same:
        if strange:
            return Reading(Meaning.UNKNOWN)
        return until([mine]) or Reading(Meaning.DID_NOT_HAPPEN)
    rivals = [other for other in unnamed if other.content_sha256 == mine.content_sha256]
    # The answer to a running write will say which effect is its own, so wait for it.
    if early := until([other for other in rivals if other.state is ActionState.CLAIMED]):
        return early
    if len(same) <= len(rivals):
        # Any of the open slots may have made them. When all are past their settle time, no more will
        # come, and it does not matter which of these equal writes gets which effect. But if there is a
        # strange effect too, one of the slots made that one, and nothing says which.
        still_open = [other for other in rivals if other.state in OPEN]
        if early := until([mine, *still_open]):
            return early
        if strange or len(still_open) < len(rivals):
            return Reading(Meaning.UNKNOWN)
        # A claimed one can still get its answer, very late. If the answer names its effect, it takes it
        # back from us. If the tool never names one, we would both keep the same effect.
        late = any(other.state is ActionState.CLAIMED for other in still_open)
        if late and tool.effect_id_field is None:
            return Reading(Meaning.UNKNOWN)
    extra = [*same[1 + len(rivals) :], *strange]
    return Reading(Meaning.HAPPENED, same[0], tuple(effect.effect_id for effect in extra))


def _without_their_own(
    action: ExternalAction, effects: list[FoundEffect], slots: list[ActionRecord]
) -> list[FoundEffect]:
    """The effects that no slot with their own content explains."""
    contents = [slot.content_sha256 for slot in slots]
    out = []
    for effect in effects:
        content = next((content for content in contents if _has_content(action, effect, content)), None)
        if content is None:
            out.append(effect)
        else:
            contents.remove(content)
    return out


# --- Reading a total ---------------------------------------------------------------------------


def total_read(action: ExternalAction, tool: ToolDef, answer: FoundTotal | None, at_ms: int) -> TotalRead | None:
    """What an attempt remembers of the total before it. `answer` is None if it could not be read. `at_ms`
    is the time of the store just before the reading started."""
    if tool.total is None:
        return None
    given = {**action.identity, **action.content}.get(tool.total.step_field or "", 1)
    step = tool.total.step * given if isinstance(given, (int, float)) and not isinstance(given, bool) else None
    if answer is None:
        return TotalRead("", None, step, at_ms)
    if isinstance(answer.value, bool) or not isinstance(answer.value, (int, float)):
        raise TypeError("read_total must return a FoundTotal with a number")
    which = [TOTAL_SCHEMA, action.org_id, action.project_id, tool.total.field, normal(answer.of)]
    return TotalRead(sha256_of(which), answer.value, step, at_ms)


def total_meaning(tool: ToolDef, claim: Claim, now: TotalRead | None) -> Reading:
    """What the total says about the attempt in `claim.record`. `now` was read before the claim was made.

    Every attempt has read the number before it wrote, so there is a row of readings, and between two of
    them it moved by the steps of the writes that landed there. This goes through all ways in which the
    known writes can explain every change. If ours is in all of them, it happened. If it is in none, it did
    not, but only once it can no longer be under way. If no way explains the changes, somebody else moved
    the number, and then it says nothing.
    """
    mine, first = claim.record, claim.record.attempt.total
    if tool.total is None or first is None or first.value is None or not first.step:
        return Reading(Meaning.UNKNOWN)
    since = looks_back_to(first, claim.others)
    writes = [_Moves(mine, first, first.step, mine.attempt.settles_at_ms, sure=False)]
    for slot in claim.others:
        if slot.state is ActionState.FAILED or _shown_at(slot, tool) <= since:
            continue
        total = slot.attempt.total
        if total is None or total.step is None:
            return Reading(Meaning.UNKNOWN)  # it moved some number, and nobody knows how far
        # If its number could not be read, it can have moved this one or another.
        sure = slot.state is ActionState.DONE and total.key == first.key
        writes.append(_Moves(slot, total, total.step, _shown_at(slot, tool), sure))
    others = [write.before for write in writes if write.before.at_ms >= since and write.before.key == first.key]
    readings = _one_after_another(first, now, claim.now_ms, others)
    ways = _ways(writes, readings)
    clear_at = max(write.shown_at_ms for write in writes)
    if ways and all(0 in way for way in ways):
        happened = True
    elif ways and not any(0 in way for way in ways) and writes[0].shown_at_ms <= readings[-1].at_ms:
        happened = False
    elif ways and clear_at > readings[-1].at_ms:
        early = now is not None and now.key == first.key
        return Reading(Meaning.TOO_EARLY, settled_at_ms=clear_at) if early else Reading(Meaning.UNKNOWN)
    else:
        # Of equal writes of one action it does not matter which ones happened, only how many did. But one
        # that is still claimed can get its answer very late, and then it did.
        equal = [i for i, write in enumerate(writes) if write.is_like(writes[0])]
        counts = {sum(i in way for i in equal) for way in ways}
        if len(counts) != 1 or any(writes[i].slot.state is ActionState.CLAIMED for i in equal):
            return Reading(Meaning.UNKNOWN)
        happened = sorted(equal, key=lambda i: writes[i].slot.slot).index(0) < counts.pop()
    after = readings[-1].value or 0.0
    by_others = after - first.value - (first.step if happened else 0.0)
    moved = TotalMoved(tool.total.field, first.value, after, first.step, by_others)
    return Reading(Meaning.HAPPENED if happened else Meaning.DID_NOT_HAPPEN, moved=moved)


def looks_back_to(first: TotalRead, others: Iterable[ActionRecord]) -> int:
    """The time of the earliest reading that helps to explain the total: `first`, or that of a write that
    was not over yet when `first` was made. A store must name every write that was not over by then."""
    overlap = (o.attempt.total for o in others if o.attempt.settles_at_ms > first.at_ms)
    return min([first.at_ms, *(total.at_ms for total in overlap if total and total.key == first.key)])


def _shown_at(slot: ActionRecord, tool: ToolDef) -> int:
    """From then on the total shows what this write did, if it did anything."""
    if slot.state is ActionState.DONE and slot.finished_at_ms is not None:
        return min(slot.finished_at_ms + _settle_ms(tool), slot.attempt.settles_at_ms)
    return slot.attempt.settles_at_ms


@dataclass(frozen=True, slots=True)
class _Moves:
    """A write that moved the number, or may have. `sure`: it did."""

    slot: ActionRecord
    before: TotalRead
    step: float
    shown_at_ms: int
    sure: bool

    def can_show_in(self, reading: TotalRead) -> bool:
        return self.before is not reading and self.before.claimed_at_ms <= reading.claimed_at_ms

    def is_like(self, other: _Moves) -> bool:
        a, b = self.slot, other.slot
        same = (a.action_key, a.content_sha256, self.step) == (b.action_key, b.content_sha256, other.step)
        return same and a.state in OPEN


def _one_after_another(
    first: TotalRead, now: TotalRead | None, now_ms: int, others: list[TotalRead]
) -> list[TotalRead]:
    """The readings of this number in order. Each took place between its `at_ms` and `claimed_at_ms`. Of two
    that overlap nobody knows which was first, so only one is used: rather `first` and `now` than others."""
    chosen = [first]
    for one in ([] if now is None else [replace(now, claimed_at_ms=now_ms)]) + others:
        apart = all(one.claimed_at_ms <= o.at_ms or o.claimed_at_ms <= one.at_ms for o in chosen)
        if one.key == first.key and apart and one is not first:
            chosen.append(one)
    return sorted(chosen, key=lambda reading: reading.at_ms)


def _ways(writes: list[_Moves], readings: list[TotalRead]) -> list[frozenset[int]]:
    """The sets of writes that can have moved the number by the last reading, so that every change between
    two readings is explained. Empty if there is none, or if there are too many to look at."""
    size = sum(abs(write.step) for write in writes) + max(abs(reading.value or 0) for reading in readings)
    # Money is often counted in binary fractions, so equal means equal but for their rounding.
    rounding = 1e-9 * max(1.0, size)
    if any(0 < abs(write.step) <= 2 * rounding for write in writes):
        return []
    start = readings[0]
    # What was over by the first reading is in its value. What was not may be in it, or come later.
    open_then = [i for i, w in enumerate(writes) if w.can_show_in(start) and w.shown_at_ms > start.at_ms]
    if len(open_then) > _MOST_OPEN:
        return []
    ways = {way for way, _ in _subsets(writes, open_then)}
    for last, reading in pairwise(readings):
        change = (reading.value or 0) - (last.value or 0)
        here = [i for i, w in enumerate(writes) if w.can_show_in(reading) and w.shown_at_ms > last.at_ms]
        must = {i for i in here if writes[i].sure and writes[i].shown_at_ms <= reading.at_ms}
        if len(here) > _MOST_OPEN:
            return []
        ways = {
            way | new
            for way in ways
            for new, moved in _subsets(writes, [i for i in here if i not in way])
            if abs(moved - change) <= rounding and must <= way | new
        }
    return list(ways)


def _subsets(writes: list[_Moves], indexes: list[int]) -> Iterable[tuple[frozenset[int], float]]:
    for count in range(len(indexes) + 1):
        for some in combinations(indexes, count):
            yield frozenset(some), sum(writes[i].step for i in some)


# --- How a write ends --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ending:
    state: ActionState
    effect_id: str | None = None
    result: Payload | None = None


def after_answer(tool: ToolDef, result: Any) -> Ending:
    """Only an answer that looks like the tool's own proves the write."""
    effect_id = None if tool.effect_id_field is None else _effect_id(result, tool.effect_id_field)
    if not _fits(tool, result) or (tool.effect_id_field is not None and effect_id is None):
        return Ending(ActionState.UNCERTAIN)
    return Ending(ActionState.DONE, effect_id, to_store(tool, result))


def after_error(tool: ToolDef, error: BaseException) -> Ending:
    no_effect = tool.errors.get(error_code(error)) is ErrorMeaning.NO_EFFECT
    return Ending(ActionState.FAILED if no_effect else ActionState.UNCERTAIN)


def _fits(tool: ToolDef, result: Any) -> bool:
    """Whether the result matches the output schema. A schema that cannot be checked in full proves
    nothing."""
    if tool.output_schema is None:
        return True
    try:
        value = copy_json(result)
    except ContractError:
        return False
    return not unsupported(tool.output_schema) and not mismatches(tool.output_schema, value)


def _effect_id(result: Any, field: str | None) -> str | None:
    value = result.get(field) if isinstance(result, dict) else None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value if isinstance(value, str) and value.strip() else None


def to_store(tool: ToolDef, result: Any) -> Payload:
    return Payload.of(result, tool.redact)


def can_replay(result: Payload | None) -> bool:
    """A part of a result is not the result, so a redacted one is not returned either."""
    return result is not None and result.state is PayloadState.COMPLETE
