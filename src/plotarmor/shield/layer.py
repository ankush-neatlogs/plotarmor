"""The Shield layer: it claims a write before the tool runs, and answers or refuses a repeat.

docs/architecture.md, section 4, is the specification, and `rules` holds its tables. This module
does what they say, one call at a time.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from plotarmor.interfaces import (
    ActionStore,
    Do,
    Flow,
    FoundEffect,
    Invocation,
    Next,
    RunLog,
    Sleep,
    Step,
    WriteRefused,
)
from plotarmor.schema import (
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    Decision,
    ExternalAction,
    Idempotency,
    Mode,
    NoIdentity,
    OnFailure,
    Payload,
    PayloadState,
    ShieldDecision,
    ToolDef,
)
from plotarmor.schema.base import copy_json
from plotarmor.shield import messages, rules
from plotarmor.shield.rules import Meaning

_logger = logging.getLogger("plotarmor.shield")

FIRST_PAUSE = 0.05  # seconds between two looks at a write that another call is making
LONGEST_PAUSE = 1.0


class Shield:
    """One Shield belongs to one run. It keeps nothing itself, so it serves any number of calls at once.

    The store is called directly, also for an async tool. A call to it is short, but a store that
    waits for a lock holds up the event loop for that time.
    """

    def __init__(
        self, store: ActionStore, log: RunLog, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """`clock` counts seconds and must be steady. The time of day is not used for anything."""
        self._store, self._log, self._clock = store, log, clock

    def handle(self, call: Invocation) -> Flow:
        tool = call.tool.definition
        if not tool.writes:
            return (yield Next(call))
        if tool.idempotency is Idempotency.NATURAL:
            # Open, closed, open again are three wanted writes, and each must reach the tool.
            reason = f"{tool.name} declares that a repeat has no second effect."
            self._record(call, Decision.NOT_NEEDED, reason, enforced=False)
            return (yield Next(call))
        guard = call.context.mode is Mode.GUARD
        job = None
        try:
            action = ExternalAction.of(call.context, tool, dict(call.arguments))
            job = _Job(call, tool, action, guard, self._clock)
            slot = None
            while slot is None:
                verdict = (yield from self._decide(job)) if guard else self._look(job)
                if verdict.decision is not Decision.RUN:
                    break
                slot = self._start(job, verdict)
        except NoIdentity as exc:
            self._record(call, Decision.UNPROTECTED, f"Not protected: {exc}.", enforced=False)
            return (yield Next(call))
        except Exception as exc:  # noqa: BLE001 - whatever fails in PlotArmor, the owner's setting decides
            self._fail(call, job, exc)  # raises if the write is refused
            return (yield Next(call))
        if slot is not None:
            return (yield from self._write(job, slot))
        self._announce(job, verdict)
        if not guard:
            return (yield Next(call))
        if verdict.decision is Decision.REPLAY:
            return verdict.result
        text = messages.refusal(verdict.decision, action, tool, verdict.slots, verdict.found)
        raise WriteRefused(verdict.decision.value, text)

    # --- Deciding ---

    def _decide(self, job: _Job) -> Generator[Step, Any, _Verdict]:
        """Guard mode. Each round reads first and claims then, so the claim knows the slot of every
        effect that the read found."""
        pause = FIRST_PAUSE
        answer: _Verdict | None = None  # to a repeat, when nothing is left to be made
        while True:
            read_at = job.read_at = job.now()
            found = yield from _read_back(job)
            attempt = job.attempt(found)
            claim = self._store.claim(job.action, attempt, job.now())
            # Never too much: time has passed since the claim, and both clocks are cut to milliseconds.
            to_store_time = claim.now_ms - job.now() - 1
            read_at += to_store_time
            if claim.outcome is ClaimOutcome.CONFLICT:
                return _conflict(claim, found, self._look_up(job, claim, found, read_at))
            if claim.outcome is ClaimOutcome.REPLAY:
                return answer or _replay(claim, found)
            if claim.outcome is ClaimOutcome.RUN:
                return _run(claim, found)
            job.earlier = claim.record
            running = claim.record.state is ActionState.CLAIMED
            if running and claim.record.attempt.settles_at_ms > read_at:
                yield from self._wait_for(
                    job, claim.record, claim.record.attempt.settles_at_ms - to_store_time
                )
                continue
            reading = rules.meaning(job.action, job.tool, claim, found, read_at)
            if reading.meaning is Meaning.HAPPENED and reading.effect is not None:
                stored = self._confirm(job, claim.record, reading.effect, reading.extra_effect_ids)
                if stored is False:
                    continue
                answer = _found(claim, found, reading.effect, reading.extra_effect_ids)
                # If another write of these is in doubt too, it may be the one that this call is for.
                if stored is None or not any(_in_doubt(slot, claim.record) for slot in claim.others):
                    return answer
            elif reading.meaning is Meaning.DID_NOT_HAPPEN:
                again = self._store.retry(claim.record, attempt, job.now())
                if again is not None:
                    return _Verdict(Decision.RUN, f"{_by(claim.record)} had no effect.", again, found)
            elif reading.meaning is Meaning.UNKNOWN:
                return _uncertain(claim, found, "nothing can tell")
            else:
                left = (reading.settled_at_ms - to_store_time - job.now()) / 1000
                yield Sleep(max(0.001, min(pause, left)))
                pause *= 2

    def _wait_for(self, job: _Job, record: ActionRecord, until: int) -> Generator[Step, Any, None]:
        """Until the write of another call ends or is past its settle time."""
        pause = FIRST_PAUSE
        while (left := until - job.now()) > 0:
            yield Sleep(min(pause, left / 1000))
            pause = min(pause * 1.5, LONGEST_PAUSE)
            slots = self._store.find(record.org_id, record.project_id, record.action_key)
            if rules.has_moved_on(next((slot for slot in slots if slot.slot == record.slot), None), record):
                return

    def _look_up(
        self, job: _Job, claim: Claim, found: tuple[FoundEffect, ...] | None, read_at: int
    ) -> tuple[ActionRecord, ...]:
        """The slots of this action, with what this one read says about those that were in doubt. An agent
        that is refused must be told what has happened, but it does not wait for that."""
        slots = [claim.record, *claim.others]
        for i, slot in enumerate(slots):
            over = slot.state is ActionState.UNCERTAIN or slot.attempt.settles_at_ms <= read_at
            if slot.action_key != claim.record.action_key or slot.state not in rules.OPEN or not over:
                continue
            others = (*slots[:i], *slots[i + 1 :])
            reading = rules.meaning(job.action, job.tool, replace(claim, record=slot, others=others), found, read_at)
            if reading.effect is not None:
                if self._confirm(job, slot, reading.effect, reading.extra_effect_ids) is not False:
                    slots[i] = _done(slot, reading.effect, reading.extra_effect_ids, read_at - 1)
        return _of_this_action(claim, slots)

    def _confirm(
        self, job: _Job, record: ActionRecord, effect: FoundEffect, extra: tuple[str, ...]
    ) -> bool | None:
        """False if the slot has moved on or the effect has another slot. None if the store fails: the
        effect is there all the same, and a later call finds it again."""
        try:
            return self._store.finish(
                record,
                ActionState.DONE,
                job.now(),
                effect_id=effect.effect_id,
                extra_effect_ids=extra,
                result=None if effect.result is None else rules.to_store(job.tool, effect.result),
                confirmed_by=ConfirmedBy.READ_BACK,
            )
        except Exception as exc:  # noqa: BLE001
            _logger.warning("the result of a read-back was not stored: %s", exc)
            return None

    def _look(self, job: _Job) -> _Verdict:
        """Observe mode: the same decision, as far as it can be made without a read and without waiting."""
        job.read_at = job.now()
        claim = self._store.claim(job.action, job.attempt(None), job.now())
        if claim.outcome is ClaimOutcome.RUN:
            return _run(claim, None)
        if claim.outcome is ClaimOutcome.REPLAY:
            return _replay(claim, None)
        if claim.outcome is ClaimOutcome.CONFLICT:
            return _conflict(claim, None, ())
        if claim.outcome is ClaimOutcome.WAIT:
            return _uncertain(claim, None, "it is still running, and observe mode does not wait")
        return _uncertain(claim, None, "observe mode does not read back")

    # --- Writing ---

    def _start(self, job: _Job, verdict: _Verdict) -> ActionRecord | None:
        """Record the decision and return the slot to write in. A write that starts too late for its
        claim would still be going on when another call takes it for lost, so it is claimed again.
        None if another call has already done so."""
        slot, start_ms = verdict.record, rules.START_MS
        while True:
            self._announce(job, verdict)
            if rules.may_start(job.tool, job.claimed, job.now()):
                return slot
            start_ms *= 2  # a slow store gets more time in each round
            again = job.attempt_with(slot.attempt.known_effect_ids, start_ms)
            renewed = self._store.retry(slot, again, job.now())
            if renewed is None:
                return None
            slot = renewed
            verdict = _Verdict(
                Decision.RUN, "Claimed again, because the claim took too long.", slot, verdict.found
            )

    def _write(self, job: _Job, slot: ActionRecord) -> Flow:
        try:
            result = yield Next(job.call)
        except BaseException as exc:
            self._end(job, slot, rules.after_error, exc)
            raise
        self._end(job, slot, rules.after_answer, result)
        return result

    def _end(
        self, job: _Job, slot: ActionRecord, ending: Callable[[ExternalAction, ToolDef, Any], rules.Ending], came: Any
    ) -> None:
        """Store how the write ended. The agent gets the tool's answer in any case. If this fails, the
        slot stays claimed, and a repeat is resolved by read-back."""
        try:
            end, now = ending(job.action, job.tool, came), job.now()
            self._store.finish(
                slot,
                end.state,
                now,
                settles_at_ms=rules.settles_after_end(job.tool, job.claimed, end, now),
                effect_id=end.effect_id,
                result=end.result,
                confirmed_by=ConfirmedBy.RESPONSE if end.state is ActionState.DONE else None,
            )
        except Exception as exc:  # noqa: BLE001
            _logger.warning("the end of a write was not stored: %s", exc)

    # --- Failing and recording ---

    def _fail(self, call: Invocation, job: _Job | None, exc: Exception) -> None:
        """PlotArmor failed before the write. `allow` is for a write that nothing is known about. Once
        the store has said that an earlier call may have made it, it is refused."""
        _logger.warning("the Shield failed before a write: %s", exc)
        tool = call.tool.definition
        earlier = job.earlier if job else None
        guard = call.context.mode is Mode.GUARD
        refuse = guard and (earlier is not None or tool.on_shield_failure is OnFailure.REFUSE)
        reason = f"PlotArmor failed: {type(exc).__name__}."
        if earlier is not None:
            reason += f" {_by(earlier)} may have made this write."
        self._record(call, Decision.SHIELD_FAILED, reason, enforced=refuse, record=earlier)
        if refuse:
            text = messages.not_checked(job.action if job else None, tool)
            raise WriteRefused(Decision.SHIELD_FAILED.value, text) from exc

    def _announce(self, job: _Job, verdict: _Verdict) -> None:
        self._record(
            job.call,
            verdict.decision,
            verdict.reason,
            enforced=job.guard,
            record=verdict.record,
            found=verdict.found,
            extra=verdict.extra,
        )

    def _record(
        self,
        call: Invocation,
        decision: Decision,
        reason: str,
        *,
        enforced: bool,
        record: ActionRecord | None = None,
        found: tuple[FoundEffect, ...] | None = None,
        extra: tuple[str, ...] = (),
    ) -> None:
        """An event that cannot be stored never stops a call. The log counts it."""
        relies_on_earlier = record is not None and decision is not Decision.RUN
        seen = None if found is None else tuple(effect.effect_id for effect in found)
        its_run = record.attempt.run_id if record and relies_on_earlier else None
        try:
            self._log.record(
                ShieldDecision(
                    call_id=call.call_id,
                    decision=decision,
                    enforced=enforced,
                    reason=reason,
                    action_key=record.action_key if record else None,
                    slot=record.slot if record else None,
                    attempt=record.attempt_number if record else None,
                    ran_as=record.attempt.call_id if record and relies_on_earlier else None,
                    found_effect_ids=seen,
                    ran_in_run=None if its_run == call.context.run_id else its_run,
                    extra_effect_ids=tuple(effect_id for effect_id in extra if effect_id in (seen or ())),
                )
            )
        except Exception as exc:  # noqa: BLE001
            _logger.warning("a decision was not recorded: %s", exc)


# --- One call ----------------------------------------------------------------------------------


@dataclass(slots=True)
class _Job:
    call: Invocation
    tool: ToolDef
    action: ExternalAction
    guard: bool
    clock: Callable[[], float]
    claimed: Attempt = field(init=False)  # the last attempt that the store was asked for, by our clock
    read_at: int = 0  # when the last read-back started
    earlier: ActionRecord | None = None  # an attempt that may have made this write already

    def now(self) -> int:
        return int(self.clock() * 1000)

    def attempt(self, found: tuple[FoundEffect, ...] | None) -> Attempt:
        known = None if found is None else tuple(effect.effect_id for effect in found)
        return self.attempt_with(known, rules.START_MS)

    def attempt_with(self, known: tuple[str, ...] | None, start_ms: int) -> Attempt:
        now = self.now()
        self.claimed = Attempt(
            run_id=self.call.context.run_id,
            call_id=self.call.call_id,
            # The store takes this for a time before its own now, but the claim can take a while to get
            # there: up to `start_ms`, or it is made again. So this is never later than the read.
            at_ms=max(0, self.read_at - start_ms),
            settles_at_ms=rules.settles_at(self.tool, now, start_ms),
            known_effect_ids=known,
        )
        return self.claimed


def _read_back(job: _Job) -> Generator[Step, Any, tuple[FoundEffect, ...] | None]:
    """The effects with this identity, or None if they cannot be read."""
    if job.call.tool.read_back is None:
        return None
    try:
        answer = yield Do(job.call.tool.read_back, (copy_json(job.action.identity),))
        return rules.check_effects(job.action, job.tool, answer)
    except Exception as exc:  # noqa: BLE001 - it is the owner's code
        _logger.warning("the read-back of %s failed: %s", job.tool.name, type(exc).__name__)
        return None


# --- What is decided ------------------------------------------------------------------------------
# The reasons are recorded, so they name no argument values: the owner may have asked never to store them.


@dataclass(frozen=True, slots=True)
class _Verdict:
    """`slots` are those of this action, for the text that the agent gets with a refusal."""

    decision: Decision
    reason: str
    record: ActionRecord
    found: tuple[FoundEffect, ...] | None
    result: Any = None
    extra: tuple[str, ...] = ()
    slots: tuple[ActionRecord, ...] = ()


_Found = tuple[FoundEffect, ...] | None


def _by(record: ActionRecord) -> str:
    return f"Call {record.attempt.call_id} in run {record.attempt.run_id}"


def _of_this_action(claim: Claim, slots: Iterable[ActionRecord]) -> tuple[ActionRecord, ...]:
    return tuple(slot for slot in slots if slot.action_key == claim.record.action_key)


def _in_doubt(slot: ActionRecord, like: ActionRecord) -> bool:
    same = slot.action_key == like.action_key and slot.content_sha256 == like.content_sha256
    return same and slot.state in rules.OPEN


def _done(record: ActionRecord, effect: FoundEffect, extra: tuple[str, ...], at_ms: int) -> ActionRecord:
    return replace(
        record,
        state=ActionState.DONE,
        effect_id=effect.effect_id,
        extra_effect_ids=extra,
        confirmed_by=ConfirmedBy.READ_BACK,
        finished_at_ms=max(at_ms, 0),
    )


def _run(claim: Claim, found: _Found) -> _Verdict:
    if claim.record.attempt_number > 1:
        reason = "The earlier try is known to have had no effect."
    elif claim.record.slot > 1:
        reason = "Fewer writes were made or tried than were asked for."
    else:
        reason = "No earlier call made this write."
    return _Verdict(Decision.RUN, reason, claim.record, found)


def _replay(claim: Claim, found: _Found) -> _Verdict:
    record = claim.record
    says = ", as a person has confirmed" if record.confirmed_by is ConfirmedBy.PERSON else ""
    reason, extra = f"{_by(record)} made this write{says}.", record.extra_effect_ids
    if record.result is not None and rules.can_replay(record.result):
        return _Verdict(Decision.REPLAY, reason, record, found, copy_json(record.result.value), extra)
    reason += f" {_lost(record.result)}"
    slots = _of_this_action(claim, (record, *claim.others))
    return _Verdict(Decision.REFUSE_DONE, reason, record, found, None, extra, slots)


def _found(claim: Claim, found: _Found, effect: FoundEffect, extra: tuple[str, ...]) -> _Verdict:
    record = claim.record
    reason = f"{_by(record)} made this write: effect {effect.effect_id} is in the target system."
    if extra:
        reason += f" There are more effects than writes: nobody asked for {', '.join(extra)}."
    if effect.result is None:
        reason += " Its result cannot be rebuilt."
        slots = _of_this_action(claim, (_done(record, effect, extra, claim.now_ms), *claim.others))
        return _Verdict(Decision.REFUSE_DONE, reason, record, found, None, extra, slots)
    return _Verdict(Decision.REPLAY, reason, record, found, effect.result, extra)


def _conflict(claim: Claim, found: _Found, slots: tuple[ActionRecord, ...]) -> _Verdict:
    reason = f"{_by(claim.record)} used this action with other content."
    return _Verdict(Decision.REFUSE_CONFLICT, reason, claim.record, found, slots=slots)


def _uncertain(claim: Claim, found: _Found, why: str) -> _Verdict:
    if claim.record.attempt.never_settles:
        why = f"the tool answered about something else, and {why}"
    reason = f"{_by(claim.record)} may have made this write: {why}."
    slots = _of_this_action(claim, (claim.record, *claim.others))
    return _Verdict(Decision.REFUSE_UNCERTAIN, reason, claim.record, found, slots=slots)


def _lost(result: Payload | None) -> str:
    if result is None:
        return "Its result was not stored."
    why = {
        PayloadState.REDACTED: "The tool's owner keeps parts of its result out of storage.",
        PayloadState.TOO_LARGE: "Its result is too large to store.",
        PayloadState.NOT_JSON: "Its result is not JSON, so it was not stored.",
    }
    return why.get(result.state, "Its result was not stored.")
