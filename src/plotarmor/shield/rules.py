"""The decisions of the Shield, without any I/O: the tables of docs/architecture.md, section 4.

The first two parts are for an ActionStore, so that two stores cannot decide differently. The rest is
for the layer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from itertools import chain, combinations, islice
from typing import Any

from plotarmor.canonical import MAX_INT
from plotarmor.contract import ContractError
from plotarmor.interfaces import FoundEffect, FoundTotal, JobState, JobStatus, error_code
from plotarmor.schema import (
    AcceptedJob,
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
from plotarmor.schema.action import NEVER_MS, normal
from plotarmor.schema.base import copy_json
from plotarmor.schema.jsonschema import mismatches, unsupported

IN_DOUBT = (ActionState.CLAIMED, ActionState.UNCERTAIN)  # a person can be asked about these
OPEN = (*IN_DOUBT, ActionState.ACCEPTED)
# What the system itself says about its write. Anything else had to guess between equal ones.
SAID = (ConfirmedBy.RESPONSE, ConfirmedBy.JOB)
TOTAL_SCHEMA = "plotarmor.total/v1"

# --- For a store: what a call may do -----------------------------------------------------------


def moved(time_ms: int, caller_now_ms: int, store_now_ms: int) -> int:
    """A time of the caller, by the clock of the store."""
    return max(0, store_now_ms + time_ms - caller_now_ms)


def on_store_clock(attempt: Attempt, caller_now_ms: int, store_now_ms: int) -> Attempt:
    start = attempt.read_at_ms
    if start is None:
        start = moved(attempt.at_ms, caller_now_ms, store_now_ms)
    return replace(
        attempt,
        at_ms=start,
        read_at_ms=None,
        settles_at_ms=moved(attempt.settles_at_ms, caller_now_ms, store_now_ms),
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
    # First the one that can only be settled by an effect: what it leaves is then for the others.
    for slot in sorted(same, key=lambda s: not s.attempt.never_settles):
        if slot.state in (ActionState.UNCERTAIN, ActionState.ACCEPTED) or (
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


def after_asking(action: ExternalAction, claim: Claim, asked: Mapping[int, ActionRecord]) -> Claim:
    """`claim` with the slots of this action as the system describes their jobs, so `accepted` now means at
    work this moment. Nothing is to be found out about such a slot, and its answer can be given again, as if
    it were done. So look on: another slot may be in doubt, and this call may be for that one."""
    slots = []
    for slot in (claim.record, *claim.others):
        ours = slot.action_key == claim.record.action_key
        slots.append(asked.get(slot.slot, slot) if ours else slot)
    ours_now = sorted((s for s in slots if s.action_key == claim.record.action_key), key=lambda s: s.slot)
    as_if = [
        replace(slot, state=ActionState.DONE, confirmed_by=ConfirmedBy.JOB)
        if slot.state is ActionState.ACCEPTED
        else slot
        for slot in ours_now
    ]
    # As many slots are live as before, so this never permits a new write.
    picked = decide(action, claim.record.attempt, as_if, claim.now_ms)
    record = next(slot for slot in ours_now if slot.slot == picked.record.slot)
    others = tuple(slot for slot in slots if slot is not record)
    return replace(claim, outcome=picked.outcome, record=record, others=others)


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


def check_may_run_again(stored: ActionRecord) -> None:
    """For `retry`, and for an end as `failed` without a settlement: both let the write be made again. The
    write of a slot that never settles did happen, so no caller can know that it did not. `stored` is the
    slot of the store, and not what the caller has sent."""
    if stored.attempt.never_settles:
        raise ValueError(
            "The tool answered about something else, so this write may have happened. Only a person can say that "
            "it did not, with `settle`. Over the service this needs a key with the scope `settle`."
        )


def check_person(
    state: ActionState, confirmed_by: ConfirmedBy | None, settlement: Settlement | None, **by_tool: object
) -> None:
    """A person's word is stored whole or not at all: who said it, and the state that follows from it. What
    only the tool can know, in `by_tool`, is refused: an agent would take it for the answer of the tool."""
    if settlement is None:
        if confirmed_by is ConfirmedBy.PERSON:
            raise ContractError("settlement", "must say which person confirmed the write")
        return
    for name, value in by_tool.items():
        if value is not None:
            raise ContractError(name, "is not for a person to say. Only the tool can")
    if confirmed_by not in (None, ConfirmedBy.PERSON):
        raise ContractError("confirmed_by", "must be person if there is a settlement")
    says = (ActionState.DONE, ConfirmedBy.PERSON) if settlement.happened else (ActionState.FAILED, None)
    if (state, confirmed_by) != says:
        raise ContractError("settlement", "does not fit `state` and `confirmed_by`")


def add_settlement(ended: ActionRecord, settlement: Settlement, now_ms: int) -> ActionRecord:
    """A person can look too early as well: a write that is still running may land after that."""
    over_at = ended.attempt.over_at_ms
    if over_at > now_ms:
        raise ValueError(f"The write may still be running. Look again in {(over_at - now_ms) // 1000 + 1} seconds.")
    # Now somebody knows, so the write is no longer one that nothing can settle.
    attempt = replace(ended.attempt, settles_at_ms=over_at)
    return replace(ended, attempt=attempt, settlements=(*ended.settlements, settlement))


def has_moved_on(stored: ActionRecord | None, record: ActionRecord) -> bool:
    return stored is None or (stored.state, stored.attempt_number, stored.job) != (
        record.state,
        record.attempt_number,
        record.job,
    )


def tried_again(record: ActionRecord, attempt: Attempt) -> ActionRecord:
    return replace(
        record,
        attempt_number=record.attempt_number + 1,
        state=ActionState.CLAIMED,
        attempt=attempt,
        finished_at_ms=None,
        job=None,
    )


def give_effect(ended: ActionRecord, others: Iterable[ActionRecord]) -> tuple[ActionRecord, ...]:
    """The slots to save so that `ended` has its effect and no effect has two slots. Empty if `ended`
    may not have it. `others` are the other slots with the same target."""
    has_one = ended.effect_id is not None
    holder = next((o for o in others if has_one and o.effect_id == ended.effect_id), None)
    if holder is None:
        return (ended,)
    if ended.confirmed_by not in SAID:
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
    return PAUSE_MS + tool.timeout_ms + _after_call_ms(tool)


def _after_call_ms(tool: ToolDef) -> int:
    """How long after the end of a call its effect can still be missing: a job may only have started."""
    return (tool.job.timeout_ms if tool.job else 0) + _settle_ms(tool)


def settles_at(tool: ToolDef, now_ms: int, start_ms: int) -> int:
    """For a write that is claimed now and starts within `start_ms`."""
    return now_ms + start_ms + _writing_ms(tool)


def may_start(tool: ToolDef, attempt: Attempt, now_ms: int) -> bool:
    """Whether a write that starts now is over when its claim says so."""
    return now_ms + _writing_ms(tool) <= attempt.settles_at_ms


def settles_after_end(tool: ToolDef, attempt: Attempt, ending: Ending, now_ms: int) -> int:
    """For a call that ended now without a clear answer. The target system may go on working until the
    timeout of the tool, also when the agent gave up long before, so the store never moves the settle
    time of the claim to earlier. `attempt` has that time by the same clock as `now_ms`."""
    over_at = now_ms + _after_call_ms(tool)
    return max(over_at, attempt.settles_at_ms) + NEVER_MS if ending.about_another else over_at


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
        if not action.fits_answer(effect.result):
            raise ValueError("read_back returned an effect whose result is about another identity")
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
    `settled_at_ms` is when a read can say more, by the clock of the store. `moved` is what a total says,
    and `why` is why it says nothing."""

    meaning: Meaning
    effect: FoundEffect | None = None
    extra_effect_ids: tuple[str, ...] = ()
    settled_at_ms: int = 0
    moved: TotalMoved | None = None
    why: str | None = None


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
        looked_up = other.confirmed_by not in SAID and other.effect_id in ids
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

    # The slots that may have made one of these, and do not say which. What one made that was over before
    # our attempt is in `known`.
    unnamed = [
        other
        for other in claim.others
        if other.state is not ActionState.FAILED
        and other.effect_id is None
        and other.attempt.settles_at_ms >= mine.attempt.at_ms
    ]
    same = [effect for effect in left if _is_the_write(action, tool, effect, mine.content_sha256)]
    strange = _without_their_own(action, [effect for effect in left if effect not in same], unnamed)

    def until(slots: list[ActionRecord]) -> Reading | None:
        times = [slot.attempt.over_at_ms for slot in slots]
        return (
            Reading(Meaning.TOO_EARLY, settled_at_ms=max(times))
            if max(times, default=0) > read_at_ms
            else None
        )

    if not same:
        if strange:
            return Reading(Meaning.UNKNOWN)
        if not mine.attempt.never_settles:
            return until([mine]) or Reading(Meaning.DID_NOT_HAPPEN)
        shown_ms = _shown_after_answer(tool, mine)
        return Reading(Meaning.TOO_EARLY, settled_at_ms=shown_ms) if shown_ms > read_at_ms else Reading(Meaning.UNKNOWN)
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
        # One that never settles cannot be made again, so its effect must not be given away.
        fixed = sum(other.attempt.never_settles for other in still_open)
        if strange or len(still_open) < len(rivals) or len(same) <= fixed:
            return Reading(Meaning.UNKNOWN)
        # Some can still hear from the system, very late. If that names their effect, they take it back from
        # us. If it does not, we would both keep the same effect. A job need not name any.
        named = tool.effect_id_field is not None and tool.job is None
        if not named and any(_may_be_told(slot) for slot in (mine, *still_open)):
            return Reading(Meaning.UNKNOWN)
    extra = [*same[1 + len(rivals) :], *strange]
    return Reading(Meaning.HAPPENED, same[0], tuple(effect.effect_id for effect in extra))


def _shown_after_answer(tool: ToolDef, slot: ActionRecord) -> int:
    """For a write whose tool answered about something else. The call is over, so an effect shows soon after
    that, or not at all."""
    return (slot.finished_at_ms or 0) + _after_call_ms(tool)


def _may_be_told(slot: ActionRecord) -> bool:
    """It can still hear from the system itself what became of it, long after we took it for lost."""
    return slot.state is ActionState.CLAIMED or slot.job is not None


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
    given = _exact({**action.identity, **action.content}.get(tool.total.step_field or "", 1))
    factor = _exact(tool.total.step)
    step = None if given is None or factor is None else factor * given
    settle_ms = tool.total.settle_ms
    if answer is None:
        return TotalRead("", None, _kept(step), at_ms, settle_ms)
    value = _exact(answer.value)
    if value is None:
        raise TypeError("read_total must return a FoundTotal with a number that JSON can hold exactly")
    which = [TOTAL_SCHEMA, action.org_id, action.project_id, tool.total.field, normal(answer.of)]
    return TotalRead(sha256_of(which), _kept(value), _kept(step), at_ms, settle_ms)


def _exact(value: Any) -> Fraction | None:
    """The number that is written there: 0.1 is a tenth, and not the binary fraction next to it. None if it is
    no number, or if a record cannot keep it as it is."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if not -MAX_INT <= value <= MAX_INT:  # also NaN and Infinity
        return None
    number = value if isinstance(value, Decimal) else Decimal(repr(value))
    # Arithmetic on Decimal would round both products and differences in the caller's context.
    digits = repr(float(number))
    return Fraction(digits) if Decimal(digits) == number else None


def _kept(number: Fraction | None) -> float | None:
    if number is None or abs(number) > MAX_INT:
        return None
    value = float(number)
    return value if Fraction(repr(value)) == number else None


OVERLAPS = Reading(Meaning.UNKNOWN, why="another write moved it at the same time, or may have")


def total_meaning(tool: ToolDef, claim: Claim, now: TotalRead | None) -> Reading:
    """What the total says about the attempt in `claim.record`. `now` was read before the claim was made.

    It says something only if ours was the one write that can have moved it between the two readings. Then
    both show what all others did, and the difference is what ours did. So any other write that the first
    reading may have missed, or that came before the second one had ended, makes it say nothing, whatever the
    numbers are: a step does not say whose it is, and two can cancel each other.
    """
    mine, first = claim.record, claim.record.attempt.total
    if tool.total is None or first is None or first.value is None or not first.step:
        return Reading(Meaning.UNKNOWN)
    if now is None or now.value is None or now.key != first.key:
        return Reading(Meaning.UNKNOWN)
    if any(o.state is not ActionState.FAILED and _shown_at(o, first) >= first.at_ms for o in claim.others):
        return OVERLAPS
    over_ms = mine.attempt.over_at_ms
    ended_ms = over_ms if mine.finished_at_ms is None else mine.finished_at_ms
    if now.at_ms <= ended_ms:  # this reading can be older than the first one, or than our write
        return Reading(Meaning.TOO_EARLY, settled_at_ms=ended_ms + 1)
    # The original deadline includes the first reader's delay. A slower copy can predate even
    # the first reading, so neither a change nor its absence proves anything yet.
    extra_ms = now.settle_ms - first.settle_ms
    if extra_ms > 0 and now.at_ms <= over_ms + extra_ms:
        return Reading(Meaning.UNKNOWN, why="this copy may still be behind")
    change = Fraction(repr(now.value)) - Fraction(repr(first.value))
    moved = TotalMoved(tool.total.field, first.value, now.value, first.step)
    if change == Fraction(repr(first.step)):
        return Reading(Meaning.HAPPENED, moved=moved)
    if change != 0:
        return Reading(Meaning.UNKNOWN, why="it moved by something else")
    if mine.attempt.never_settles:
        shown_ms = _shown_after_answer(tool, mine)
        if now.at_ms <= shown_ms:
            return Reading(Meaning.TOO_EARLY, settled_at_ms=shown_ms + 1)
        return Reading(Meaning.UNKNOWN, why="it has not moved")
    if now.at_ms <= over_ms:
        return Reading(Meaning.TOO_EARLY, settled_at_ms=over_ms + 1)
    return Reading(Meaning.DID_NOT_HAPPEN, moved=moved)


def _shown_at(slot: ActionRecord, first: TotalRead) -> int:
    """From then on, a reading like `first` shows what this write did, if it did anything. It can be as far
    behind as its own tool says, or that of the write."""
    total, over_ms = slot.attempt.total, slot.attempt.over_at_ms
    if total is None:  # nobody knows how long that one takes to show
        return over_ms + first.settle_ms
    if slot.state is ActionState.DONE and slot.finished_at_ms is not None:
        over_ms = min(over_ms, slot.finished_at_ms)
    return over_ms + max(first.settle_ms, total.settle_ms)


# --- How a write ends --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ending:
    """`about_another`: the tool says that it did something, and not that it did what was asked."""

    state: ActionState
    effect_id: str | None = None
    result: Payload | None = None
    job: AcceptedJob | None = None
    about_another: bool = False


def after_answer(action: ExternalAction, tool: ToolDef, result: Any) -> Ending:
    """Only an answer that looks like the tool's own, and is about the thing of the call, proves the write.
    One of a tool with a job proves no more than that the job has started."""
    if not action.fits_answer(result):
        return Ending(ActionState.UNCERTAIN, about_another=True)
    if tool.job is not None:
        job_id = _effect_id(result, tool.job.id_field)
        if job_id is None or not _fits(tool, result):
            return Ending(ActionState.UNCERTAIN)
        return Ending(ActionState.ACCEPTED, job=AcceptedJob(job_id, to_store(tool, result)))
    effect_id = None if tool.effect_id_field is None else _effect_id(result, tool.effect_id_field)
    if not _fits(tool, result) or (tool.effect_id_field is not None and effect_id is None):
        return Ending(ActionState.UNCERTAIN)
    return Ending(ActionState.DONE, effect_id, to_store(tool, result))


def after_batch_item(action: ExternalAction, tool: ToolDef, result: Any) -> Ending:
    """Judge one item of a declared batch response without trusting unclear status words."""
    batch = tool.batch
    if batch is None or not isinstance(result, Mapping):
        return Ending(ActionState.UNCERTAIN)
    status = result.get(batch.status_field)
    if not isinstance(status, str):
        return Ending(ActionState.UNCERTAIN)
    word = status.strip().casefold()
    if word in {item.strip().casefold() for item in batch.not_done}:
        return Ending(ActionState.FAILED)
    if word not in {item.strip().casefold() for item in batch.done}:
        if tool.job is not None:
            job_id = _effect_id(result, tool.job.id_field)
            if job_id is not None and _fits(tool, result):
                return Ending(ActionState.ACCEPTED, job=AcceptedJob(job_id, to_store(tool, result)))
        return Ending(ActionState.UNCERTAIN)
    effect_id = None if tool.effect_id_field is None else _effect_id(result, tool.effect_id_field)
    if tool.effect_id_field is not None and effect_id is None:
        return Ending(ActionState.UNCERTAIN)
    return Ending(ActionState.DONE, effect_id=effect_id, result=to_store(tool, result))
def after_error(action: ExternalAction, tool: ToolDef, error: BaseException) -> Ending:
    no_effect = tool.errors.get(error_code(error)) is ErrorMeaning.NO_EFFECT
    return Ending(ActionState.FAILED if no_effect else ActionState.UNCERTAIN)


def check_status(tool: ToolDef, job_id: str, answer: Any) -> JobStatus:
    """What `job_status` returned for this job, with a successful result checked against the tool contract."""
    status = answer if isinstance(answer, JobStatus) else JobStatus(answer)
    state = JobState(status.state)
    if status.effect_id is not None and not (isinstance(status.effect_id, str) and status.effect_id.strip()):
        raise TypeError("the effect_id of a JobStatus must be text")
    if state is JobState.SUCCEEDED and status.result is not None and not _fits(tool, status.result):
        raise ValueError("the result of a succeeded job does not match output_schema")
    about = _effect_id(status.result, tool.job.id_field) if tool.job else None
    if about is not None and about != job_id:
        raise ValueError("the result is that of another job")
    named = _effect_id(status.result, tool.effect_id_field)
    if None not in (named, status.effect_id) and named != status.effect_id:
        raise ValueError("the result of a job names another effect than its status")
    return JobStatus(state, status.effect_id, status.result)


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
