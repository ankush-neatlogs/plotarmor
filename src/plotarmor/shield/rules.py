"""The decisions of the Shield, without any I/O: the tables of docs/architecture.md, section 4.

The first two parts are for an ActionStore, so that two stores cannot decide differently. The rest is
for the layer.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import chain, combinations, islice
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.interfaces import FoundEffect, error_code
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
    sha256_of,
)
from plotarmor.schema.action import NEVER_MS, clearly_same, normal
from plotarmor.schema.base import copy_json
from plotarmor.schema.jsonschema import mismatches, unsupported

OPEN = (ActionState.CLAIMED, ActionState.UNCERTAIN)

# --- For a store: what a call may do -----------------------------------------------------------


def moved(time_ms: int, caller_now_ms: int, store_now_ms: int) -> int:
    """A time of the caller, by the clock of the store."""
    return max(0, store_now_ms + time_ms - caller_now_ms)


def on_store_clock(attempt: Attempt, caller_now_ms: int, store_now_ms: int) -> Attempt:
    return replace(
        attempt,
        at_ms=moved(attempt.at_ms, caller_now_ms, store_now_ms),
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


def check_may_run_again(stored: ActionRecord) -> None:
    """For `retry`, and for an end as `failed` without a settlement: both let the write be made again. The
    write of a slot that never settles did happen, so no caller can know that it did not. `stored` is the
    slot of the store, and not what the caller has sent."""
    if stored.attempt.never_settles:
        raise ValueError(
            "The tool answered about something else, so this write may have happened. Only a person can say that "
            "it did not, with `settle`. Over the service this needs a key with the scope `settle`."
        )


def add_settlement(ended: ActionRecord, settlement: Settlement, now_ms: int) -> ActionRecord:
    """A person can look too early as well: a write that is still running may land after that."""
    over_at = ended.attempt.over_at_ms
    if over_at > now_ms:
        raise ValueError(f"The write may still be running. Look again in {(over_at - now_ms) // 1000 + 1} seconds.")
    # Now somebody knows, so the write is no longer one that nothing can settle.
    attempt = replace(ended.attempt, settles_at_ms=over_at)
    return replace(ended, attempt=attempt, settlements=(*ended.settlements, settlement))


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
    return tool.read_back.settle_ms if tool.read_back else 0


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


def settles_after_end(tool: ToolDef, attempt: Attempt, ending: Ending, now_ms: int) -> int:
    """For a call that ended now without a clear answer. The target system may go on working until the
    timeout of the tool, also when the agent gave up long before, so the store never moves the settle
    time of the claim to earlier. `attempt` has that time by the same clock as `now_ms`."""
    over_at = now_ms + _settle_ms(tool)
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
    `settled_at_ms` is when a read can say more, by the clock of the store."""

    meaning: Meaning
    effect: FoundEffect | None = None
    extra_effect_ids: tuple[str, ...] = ()
    settled_at_ms: int = 0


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
        times = [slot.attempt.over_at_ms for slot in slots]
        return (
            Reading(Meaning.TOO_EARLY, settled_at_ms=max(times))
            if max(times, default=0) > read_at_ms
            else None
        )

    if not same:
        if strange:
            return Reading(Meaning.UNKNOWN)
        never = Meaning.UNKNOWN if mine.attempt.never_settles else Meaning.DID_NOT_HAPPEN
        return until([mine]) or Reading(never)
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


# --- How a write ends --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ending:
    """`about_another`: the tool says that it did something, and not that it did what was asked."""

    state: ActionState
    effect_id: str | None = None
    result: Payload | None = None
    about_another: bool = False


def after_answer(action: ExternalAction, tool: ToolDef, result: Any) -> Ending:
    """Only an answer that looks like the tool's own, and is about the thing of the call, proves the write."""
    if not _is_about(action, result):
        return Ending(ActionState.UNCERTAIN, about_another=True)
    effect_id = None if tool.effect_id_field is None else _effect_id(result, tool.effect_id_field)
    if not _fits(tool, result) or (tool.effect_id_field is not None and effect_id is None):
        return Ending(ActionState.UNCERTAIN)
    return Ending(ActionState.DONE, effect_id, to_store(tool, result))


def _is_about(action: ExternalAction, result: Any) -> bool:
    """Whether each identity field that the answer has is clearly that of the call. A field that is null
    or not there says nothing. Only the fields of the answer itself count, and not what is inside them."""
    if not isinstance(result, dict):
        return True
    try:
        shown = {name: result.get(name) for name in action.identity}
        return all(value is None or clearly_same(value, action.identity[name]) for name, value in shown.items())
    except Exception:  # noqa: BLE001 - it is the tool's own object, and nobody could look at all of it
        return False


def after_error(action: ExternalAction, tool: ToolDef, error: BaseException) -> Ending:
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
