"""The Shield layer: it claims a write before the tool runs, and answers or refuses a repeat.

docs/architecture.md, section 4, is the specification, and `rules` holds its tables. This module
does what they say, one call at a time.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import math
import threading
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from typing import Any

from plotarmor.interfaces import (
    ActionStore,
    Do,
    Flow,
    FoundEffect,
    Invocation,
    JobState,
    JobStatus,
    Next,
    RunLog,
    Sleep,
    Step,
    WriteRefused,
    error_code,
)
from plotarmor.schema import (
    FAULT_ERRORS,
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
    TotalMoved,
    TotalRead,
)
from plotarmor.schema.action import NEVER_MS, clearly_same
from plotarmor.schema.base import copy_json
from plotarmor.shield import messages, rules
from plotarmor.shield.rules import Meaning

_logger = logging.getLogger("plotarmor.shield")

FIRST_PAUSE = 0.05  # seconds between two looks at a write that another call is making
LONGEST_PAUSE = 1.0
ONE_QUESTION_MS = 1_000  # for the status of a job, if the owner does not want to wait at all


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
        self._errors: dict[tuple[str, int], str] = {}  # by slot, the error that left it in doubt in this run
        self._told: set[tuple[str, str]] = set()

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
        if tool.batch is not None and guard:
            return (yield from self._handle_batch(call))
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
        try:
            text = messages.refusal(
                verdict.decision,
                action,
                tool,
                verdict.slots,
                verdict.found,
                moved=verdict.moved,
                because=verdict.because,
                again_in_ms=verdict.again_in_ms,
                error_code=verdict.error_code,
            )
        except Exception as exc:  # noqa: BLE001 - it stays refused, also if we cannot say why
            _logger.error("the refusal of %s could not be explained: %s", tool.name, type(exc).__name__)
            text = messages.not_checked(action, tool)
        raise WriteRefused(verdict.decision.value, text)

    def _handle_batch(self, call: Invocation) -> Flow:
        tool = call.tool.definition
        batch = tool.batch
        assert batch is not None
        jobs: list[_Job] = []
        try:
            raw = call.arguments.get(batch.items_field)
            if not isinstance(raw, list) or not raw or any(not isinstance(item, Mapping) for item in raw):
                raise NoIdentity(f"the call to {tool.name} has no list of item objects")
            actions = [ExternalAction.item_of(call.context, tool, item, raw) for item in raw]
            jobs = [_Job(call, tool, action, True, self._clock) for action in actions]
            verdicts = yield from self._decide_batch(jobs)
        except NoIdentity as exc:
            self._record(call, Decision.UNPROTECTED, f"Not protected: {exc}.", enforced=False)
            return (yield Next(call))
        except Exception as exc:  # noqa: BLE001 - the owner's setting decides
            self._fail(call, jobs[0] if jobs else None, exc)
            return (yield Next(call))

        hard = [verdict for verdict in verdicts if verdict.decision not in (Decision.RUN, Decision.REPLAY)]
        for index, verdict in enumerate(verdicts):
            if verdict.decision is not Decision.RUN:
                self._announce(jobs[index], verdict)
        if hard:
            decision = hard[0].decision
            text = self._batch_refusal(jobs, verdicts)
            raise WriteRefused(decision.value, text)

        slots: dict[int, ActionRecord] = {}
        run_indices: list[int] = []
        for index, verdict in enumerate(verdicts):
            if verdict.decision is Decision.RUN:
                slot = self._start(jobs[index], verdict)
                if slot is None:
                    raise WriteRefused(Decision.SHIELD_FAILED.value, messages.not_checked(jobs[index].action, tool))
                slots[index] = slot
                run_indices.append(index)
        if not run_indices:
            return self._merge_batch_result(call, verdicts, {}, (), None)

        items = call.arguments[batch.items_field]
        subset = [items[index] for index in run_indices]
        execute = getattr(call.execute, "with_argument", None)
        if execute is None:
            raise WriteRefused(Decision.SHIELD_FAILED.value, messages.not_checked(jobs[run_indices[0]].action, tool))
        subcall = replace(
            call,
            arguments={**call.arguments, batch.items_field: subset},
            execute=execute(batch.items_field, subset),
        )
        try:
            answer = yield Next(subcall)
        except BaseException as exc:
            for index in run_indices:
                self._end(jobs[index], slots[index], rules.after_error, exc)
            raise
        item_results = self._batch_item_results(tool, jobs, run_indices, answer)
        self._finish_batch(jobs, slots, item_results)
        return self._merge_batch_result(call, verdicts, item_results, run_indices, answer)

    def _decide_batch(self, jobs: Sequence[_Job]) -> Generator[Step, Any, tuple[_Verdict, ...]]:
        found: list[tuple[FoundEffect, ...] | None] = []
        totals: list[TotalRead | None] = []
        attempts: list[Attempt] = []
        for job in jobs:
            job.read_at, job.could_not_look = job.now(), False
            if job.call.tool.read_back is not None:
                job.read_at_store = self._store.now_ms()
            found.append((yield from _read_back(job)))
            totals.append((yield from self._read_total(job)))
            attempts.append(job.attempt(found[-1], totals[-1]))
        claims = self._store.claim_batch(tuple(job.action for job in jobs), tuple(attempts), jobs[0].now())
        verdicts: list[_Verdict] = []
        for job, claim, item_found in zip(jobs, claims, found, strict=True):
            job.earlier = claim.record
            if claim.outcome is ClaimOutcome.RUN:
                verdicts.append(_run(claim, item_found))
            elif claim.outcome is ClaimOutcome.REPLAY:
                verdicts.append(_replay(claim, item_found))
            elif claim.outcome is ClaimOutcome.CONFLICT:
                verdicts.append(_conflict(claim, item_found))
            elif claim.outcome is ClaimOutcome.WAIT:
                verdicts.append(_uncertain(claim, item_found, "another call is still running"))
            else:
                verdicts.append(_uncertain(claim, item_found, "an earlier call may still be at work"))
        if any(claim.outcome is ClaimOutcome.CONFLICT for claim in claims):
            stored_conflict = any(
                claim.outcome is ClaimOutcome.CONFLICT
                and any(slot.slot == claim.record.slot for slot in self._store.find(claim.record.org_id, claim.record.project_id, claim.record.action_key))
                for claim in claims
            )
            if stored_conflict:
                return tuple(verdicts)
        if any(claim.outcome in (ClaimOutcome.RESOLVE, ClaimOutcome.WAIT, ClaimOutcome.CONFLICT) for claim in claims):
            for index, (job, claim) in enumerate(zip(jobs, claims, strict=True)):
                if claim.outcome in (ClaimOutcome.RESOLVE, ClaimOutcome.WAIT) or (
                    claim.outcome is ClaimOutcome.CONFLICT
                    and not any(slot.slot == claim.record.slot for slot in self._store.find(
                        claim.record.org_id, claim.record.project_id, claim.record.action_key
                    ))
                ):
                    verdicts[index] = yield from self._decide(job)
        return tuple(verdicts)

    def _batch_refusal(self, jobs: Sequence[_Job], verdicts: Sequence[_Verdict]) -> str:
        tool = jobs[0].tool
        items = []
        for index, verdict in enumerate(verdicts, 1):
            if verdict.decision in (Decision.RUN, Decision.REPLAY):
                continue
            identity = ", ".join(
                f"{name} {value}"
                for name, value in jobs[index - 1].action.identity.items()
                if name not in tool.redact
            ) or "one item"
            items.append(f"item {index} ({identity})")
        named = ", ".join(items)
        return (
            f"{tool.name} was not run. {named} is unclear or conflicts with an earlier item. "
            "No item of this batch was sent. Do not retry the unclear item with other values."
        )

    def _batch_item_results(
        self, tool: ToolDef, jobs: Sequence[_Job], run_indices: Sequence[int], answer: Any
    ) -> dict[int, Any]:
        if not isinstance(answer, Mapping) or tool.batch is None:
            return {}
        raw = answer.get(tool.batch.results_field)
        if not isinstance(raw, list):
            return {}
        if tool.batch.result_by == "position":
            return {index: item for index, item in zip(run_indices, raw, strict=False)}
        out: dict[int, Any] = {}
        used: set[int] = set()
        for index in run_indices:
            for position, item in enumerate(raw):
                if position in used or not isinstance(item, Mapping):
                    continue
                if all(
                    name in item and clearly_same(item[name], jobs[index].action.identity[name])
                    for name in tool.item_identity_fields
                ):
                    out[index], used = item, used | {position}
                    break
        return out

    def _finish_batch(self, jobs: Sequence[_Job], slots: Mapping[int, ActionRecord], results: Mapping[int, Any]) -> None:
        for index, slot in slots.items():
            job = jobs[index]
            end = rules.after_batch_item(job.action, job.tool, results.get(index))
            try:
                now = job.now()
                self._store.finish(
                    slot,
                    end.state,
                    now,
                    settles_at_ms=rules.settles_after_end(job.tool, job.claimed, end, now),
                    effect_id=end.effect_id,
                    result=end.result,
                    confirmed_by=ConfirmedBy.RESPONSE if end.state is ActionState.DONE else None,
                    job=end.job,
                )
            except Exception as exc:  # noqa: BLE001 - the store may fail after the target answered
                _logger.warning("the end of a batch item was not stored: %s", type(exc).__name__)

    def _merge_batch_result(
        self,
        call: Invocation,
        verdicts: Sequence[_Verdict],
        results: Mapping[int, Any],
        run_indices: Sequence[int],
        answer: Any,
    ) -> Any:
        tool = call.tool.definition
        if tool.batch is None or not isinstance(call.arguments, Mapping):
            return None
        original = call.arguments.get(tool.batch.items_field)
        if not isinstance(original, list):
            return answer
        if isinstance(answer, Mapping):
            merged = copy_json(answer)
            raw = answer.get(tool.batch.results_field)
            if not isinstance(raw, list):
                return merged
        else:
            merged = {tool.batch.results_field: []}
        by_index = dict(results)
        for index, verdict in enumerate(verdicts):
            if verdict.decision is Decision.REPLAY:
                by_index[index] = verdict.result
        merged[tool.batch.results_field] = [by_index.get(index) for index in range(len(original))]
        return merged


    def _decide(self, job: _Job) -> Generator[Step, Any, _Verdict]:
        """Guard mode. Each round reads first and claims then, so the claim knows the slot of every
        effect that the read found."""
        pause = FIRST_PAUSE
        read_pause = 0.5
        first_early_read = True
        answer: _Verdict | None = None  # to a repeat, when nothing is left to be made
        while True:
            job.read_at, job.could_not_look = job.now(), False
            if job.call.tool.read_back is not None:
                job.read_at_store = self._store.now_ms()
            found = yield from _read_back(job)
            total = yield from self._read_total(job)
            attempt = job.attempt(found, total)
            claim = self._store.claim(job.action, attempt, job.now())
            if claim.outcome is ClaimOutcome.RUN:
                return _run(claim, found)
            # Never too much: time has passed since the claim, and both clocks are cut to milliseconds.
            to_store_time = claim.now_ms - job.now() - 1
            read_at = job.read_at + to_store_time
            job.earlier = claim.record
            asked = yield from self._ask_about_jobs(job, claim)
            if asked is None:
                continue  # a job could have made its effect during the status call
            # `claim.others` has what moved the total since the first slot was tried, and not since another.
            total_is_about_it = asked.record.slot == claim.record.slot
            claim = asked
            if claim.outcome is ClaimOutcome.CONFLICT:
                total = total if total_is_about_it else None
                freed, wait_until = self._free_empty_slots(job, claim, found, total, read_at)
                if freed:
                    continue
                if wait_until is None:
                    return self._conflict(job, claim, found, total, read_at)
                if job.now() < job.gives_up_at:
                    # At least a moment, also if the last read was early by less than that.
                    until = max(min(wait_until, job.gives_up_at), job.now() + 1)
                    yield from self._wait_for(job, claim.record, until)
                    continue
                verdict = self._conflict(job, claim, found, total, read_at)
                return replace(verdict, again_in_ms=max(0, wait_until - job.now()))
            if claim.outcome is ClaimOutcome.REPLAY:
                return answer or _replay(claim, found)
            running = claim.record.state is ActionState.CLAIMED
            if running and claim.record.attempt.settles_at_ms > read_at:
                if job.now() >= job.gives_up_at:
                    over_in_ms = claim.record.attempt.settles_at_ms - claim.now_ms
                    return _uncertain(claim, found, "it may still be at work", again_in_ms=over_in_ms)
                until = min(claim.record.attempt.settles_at_ms - to_store_time, job.gives_up_at)
                yield from self._wait_for(job, claim.record, until)
                continue
            reading = _meaning(job, claim, found, total, read_at)
            if job.tool.total is not None and not total_is_about_it:
                reading = rules.OVERLAPS  # with the job that is at work
            if reading.meaning is Meaning.HAPPENED:
                stored = self._confirm(job, claim.record, reading)
                if stored is False:
                    continue
                answer = _found(claim, found, reading)
                # If another write of these is in doubt too, it may be the one that this call is for.
                if stored is None or not any(_in_doubt(slot, claim.record) for slot in claim.others):
                    return answer
            elif reading.meaning is Meaning.DID_NOT_HAPPEN:
                again = self._store.retry(claim.record, attempt, job.now())
                if again is not None:
                    self._errors.pop((claim.record.action_key, claim.record.slot), None)
                    reason = f"{_by(claim.record)} had no effect{_as_shown(reading.moved)}."
                    return _Verdict(Decision.RUN, reason, again, found, moved=reading.moved)
            elif reading.meaning is Meaning.UNKNOWN:
                why = "nothing can tell"
                if job.tool.total is not None and reading.why is not None:
                    why = f"{job.tool.total.field} cannot show it, because {reading.why}"
                soon = 0 if job.could_not_look else None
                return _uncertain(claim, found, why, because=reading.why, again_in_ms=soon)
            if reading.meaning is Meaning.TOO_EARLY:
                left = min(reading.settled_at_ms - to_store_time, job.gives_up_at) - job.now()
                if job.now() >= job.gives_up_at:
                    over_in_ms = reading.settled_at_ms - claim.now_ms
                    return _uncertain(claim, found, "it may still happen", again_in_ms=over_in_ms)
                if first_early_read and job.tool.job is not None:
                    delay = left / 2000
                else:
                    delay = min(read_pause, left / 1000)
                yield Sleep(max(0.001, delay))
                read_pause = min(read_pause * 2, LONGEST_PAUSE)
                first_early_read = False
                continue
            elif job.now() >= job.gives_up_at and reading.settled_at_ms > claim.now_ms:
                over_in_ms = reading.settled_at_ms - claim.now_ms
                return _uncertain(claim, found, "it may still happen", again_in_ms=over_in_ms)
            else:
                left = min(reading.settled_at_ms - to_store_time, job.gives_up_at) - job.now()
                yield Sleep(max(0.001, min(pause, left / 1000)))
                pause *= 2

    def _wait_for(self, job: _Job, record: ActionRecord, until: float) -> Generator[Step, Any, None]:
        """Until the write of another call ends or is past its settle time."""
        pause = FIRST_PAUSE
        while (left := until - job.now()) > 0:
            yield Sleep(min(pause, left / 1000))
            pause = min(pause * 1.5, LONGEST_PAUSE)
            slots = self._store.find(record.org_id, record.project_id, record.action_key)
            if rules.has_moved_on(next((slot for slot in slots if slot.slot == record.slot), None), record):
                return

    def _read_total(self, job: _Job) -> Generator[Step, Any, TotalRead | None]:
        """The total that this write moves. The time of the store comes first: what was over by then is
        in the number."""
        if job.tool.total is None:
            return None
        at_ms, answer = self._store.now_ms(), None
        if job.call.tool.read_total is not None:
            try:
                answer = yield from job.ask(job.call.tool.read_total, copy_json(job.action.identity))
                return rules.total_read(job.action, job.tool, answer, at_ms)
            except Exception as exc:  # noqa: BLE001 - it is the owner's code
                _logger.warning("the total of %s could not be read: %s", job.tool.name, type(exc).__name__)
        return rules.total_read(job.action, job.tool, None, at_ms)

    def _ask_about_jobs(self, job: _Job, claim: Claim) -> Generator[Step, Any, Claim | None]:
        """What the system says about the jobs of this action. In the claim that comes back, `accepted` means
        at work this moment, and what nobody can tell about is `uncertain`. None if a job has ended: the
        store knows it now, so claim again."""
        asked, ended = {}, False
        slots = (claim.record, *claim.others)
        ids = [
            slot.job.job_id
            for slot in slots
            if slot.tool == job.tool.name and slot.job and slot.state is not ActionState.FAILED
        ]
        for slot in slots:
            if slot.action_key != claim.record.action_key or slot.job is None or slot.state not in rules.OPEN:
                continue
            status = JobStatus(JobState.UNKNOWN)
            can_ask = not slot.job.shared and ids.count(slot.job.job_id) == 1
            if can_ask and not slot.attempt.never_settles:
                status = yield from _job_status(job, slot.job.job_id)
            if status.state is JobState.FAILED:
                self._store.finish(slot, ActionState.FAILED, job.now())
                ended = True
            elif status.state is JobState.SUCCEEDED and not job.action.fits_answer(status.result):
                # Like such an answer of the tool. From now on nothing that this job says is about our write.
                now = job.now()
                over_at = max(slot.attempt.settles_at_ms - claim.now_ms, 0) + now
                self._store.finish(slot, ActionState.UNCERTAIN, now, settles_at_ms=over_at + NEVER_MS)
                ended = True
            elif status.state is JobState.SUCCEEDED:
                self._store.finish(
                    slot,
                    ActionState.DONE,
                    job.now(),
                    effect_id=status.effect_id,
                    result=slot.job.answer if status.result is None else rules.to_store(job.tool, status.result),
                    confirmed_by=ConfirmedBy.JOB,
                )
                ended = True
            elif status.state is JobState.RUNNING:
                asked[slot.slot] = replace(slot, state=ActionState.ACCEPTED)
            else:
                if slot.state is ActionState.ACCEPTED:  # from now on a person can settle it
                    self._store.finish(slot, ActionState.UNCERTAIN, job.now())
                asked[slot.slot] = replace(slot, state=ActionState.UNCERTAIN)
        if ended:
            return None
        return rules.after_asking(job.action, claim, asked) if asked else claim

    def _free_empty_slots(
        self,
        job: _Job,
        claim: Claim,
        found: tuple[FoundEffect, ...] | None,
        total: TotalRead | None,
        read_at: int,
    ) -> tuple[bool, int | None]:
        """A call with other values comes after an error of the tool. Free each slot in doubt whose write did
        not happen, by the same proof that lets a repeat write again. Also returns when a new read can say
        more, by our own clock: never None if this one was too early."""
        slots = [claim.record, *claim.others]
        mine = [slot for slot in slots if slot.action_key == claim.record.action_key]
        after_error = any(self._errors.get((s.action_key, s.slot), "timeout") != "timeout" for s in mine)
        if job.action.allowed_same <= 0 or not after_error:
            return False, None
        freed, wait_until = False, None
        for slot in mine:
            if slot.state not in rules.IN_DOUBT or slot.attempt.never_settles:
                continue
            if job.tool.total is not None and slot is not claim.record:
                continue  # `claim.others` has what moved the total since the attempt of `claim.record`
            about = replace(claim, record=slot, others=tuple(other for other in slots if other is not slot))
            reading = _meaning(job, about, found, total, read_at)
            if reading.meaning is Meaning.TOO_EARLY:
                wait_until = max(wait_until or 0, reading.settled_at_ms)
            elif reading.meaning is Meaning.DID_NOT_HAPPEN:
                freed = self._store.finish(slot, ActionState.FAILED, job.now()) or freed
        if wait_until is not None:
            wait_until -= claim.now_ms - job.now() - 1
        return freed, wait_until

    def _conflict(
        self,
        job: _Job,
        claim: Claim,
        found: tuple[FoundEffect, ...] | None,
        total: TotalRead | None,
        read_at: int,
    ) -> _Verdict:
        """With what this one read says about the slots of this action that were in doubt. An agent that is
        refused must be told what has happened, but it does not wait for that."""
        slots, moved = [claim.record, *claim.others], None
        for i, slot in enumerate(slots):
            if job.tool.total is not None and slot is not claim.record:
                continue  # `claim.others` has what moved the total since the attempt of `claim.record`
            over = slot.state is ActionState.UNCERTAIN or slot.attempt.settles_at_ms <= read_at
            if slot.action_key != claim.record.action_key or slot.state not in rules.IN_DOUBT or not over:
                continue
            about = replace(claim, record=slot, others=(*slots[:i], *slots[i + 1 :]))
            reading = _meaning(job, about, found, total, read_at)
            if reading.meaning is Meaning.HAPPENED and self._confirm(job, slot, reading) is not False:
                slots[i], moved = _done(slot, reading, read_at - 1), reading.moved
        verdict = _conflict(claim, found, _of_this_action(claim, slots), moved)
        for slot in verdict.slots:
            if code := self._errors.get((slot.action_key, slot.slot)):
                return replace(verdict, error_code=code)
        return verdict

    def _confirm(self, job: _Job, record: ActionRecord, reading: rules.Reading) -> bool | None:
        """False if the slot has moved on or the effect has another slot. None if the store fails: the
        effect is there all the same, and a later call finds it again."""
        effect = reading.effect
        try:
            return self._store.finish(
                record,
                ActionState.DONE,
                job.now(),
                effect_id=effect.effect_id if effect else None,
                extra_effect_ids=reading.extra_effect_ids,
                result=rules.to_store(job.tool, effect.result) if effect and effect.result is not None else None,
                confirmed_by=ConfirmedBy.READ_BACK if effect else ConfirmedBy.TOTAL,
            )
        except Exception as exc:  # noqa: BLE001
            _logger.warning("the result of a read-back was not stored: %s", exc)
            return None

    def _look(self, job: _Job) -> _Verdict:
        """Observe mode: the same decision, as far as it can be made without a read and without waiting."""
        job.read_at = job.now()
        # A total is not read here. But the write moves one, and others that compare it must know.
        total = rules.total_read(job.action, job.tool, None, 0)
        claim = self._store.claim(job.action, job.attempt(None, total), job.now())
        if claim.outcome is ClaimOutcome.RUN:
            return _run(claim, None)
        if claim.outcome is ClaimOutcome.REPLAY:
            return _replay(claim, None)
        if claim.outcome is ClaimOutcome.CONFLICT:
            return _conflict(claim, None)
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
            again = job.attempt_with(slot.attempt.known_effect_ids, slot.attempt.total, start_ms)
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
        """Store how the write ended. The agent gets what the tool gave in any case, whatever goes wrong
        here. If the store fails, the slot stays claimed, and a repeat is resolved by read-back."""
        try:
            end = ending(job.action, job.tool, came)
        except Exception as exc:  # noqa: BLE001 - a mistake of ours, or an answer that fails when it is read
            _logger.error("the end of %s could not be judged, so it is unclear: %s", job.tool.name, type(exc).__name__)
            # After an answer the write was made, as far as anybody knows, so nothing found proves nothing.
            answered = ending is not rules.after_error
            end = rules.Ending(ActionState.UNCERTAIN, about_another=answered)
        if isinstance(came, Exception) and end.state is ActionState.UNCERTAIN:
            self._note(job, slot, came)
        try:
            now = job.now()
            more: dict[str, Any] = {} if end.job is None else {"job": end.job}
            self._store.finish(
                slot,
                end.state,
                now,
                settles_at_ms=rules.settles_after_end(job.tool, job.claimed, end, now),
                effect_id=end.effect_id,
                result=end.result,
                confirmed_by=ConfirmedBy.RESPONSE if end.state is ActionState.DONE else None,
                **more,
            )
        except Exception as exc:  # noqa: BLE001 - the store may fail after the target answered
            _logger.warning("the end of a write was not stored: %s", exc)

    def _note(self, job: _Job, slot: ActionRecord, error: Exception) -> None:
        """Remember an error that left the write in doubt, and tell the owner once if declaring it may help."""
        try:
            code = error_code(error)
        except Exception:  # noqa: BLE001 - `code` can be made by code that fails
            code = type(error).__name__
        self._errors[slot.action_key, slot.slot] = code
        if code in FAULT_ERRORS:
            return  # in a test we have made it ourselves, and docs/faults.md says how to declare it
        if (job.tool.name, code) not in self._told and messages.may_be_declared(job.tool, code):
            self._told.add((job.tool.name, code))
            _logger.warning("%s failed, and nobody knows if it wrote something. %s", job.tool.name, messages.declare(code))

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
        total = job.tool.total
        hidden = total is not None and not {total.field, total.step_field}.isdisjoint(job.tool.redact)
        self._record(
            job.call,
            verdict.decision,
            verdict.reason,
            enforced=job.guard,
            record=verdict.record,
            found=verdict.found,
            extra=verdict.extra,
            moved=None if hidden else verdict.moved,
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
        moved: TotalMoved | None = None,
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
                    total=moved,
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
    read_at_store: int | None = None
    could_not_look: bool = False  # the target system was asked since then, and did not answer
    gives_up_at: float = field(init=False)  # it then stops waiting for a job
    asks_until: float = field(init=False)  # and then no longer asks about one
    earlier: ActionRecord | None = None  # an attempt that may have made this write already

    def __post_init__(self) -> None:
        wait_ms = self.tool.job.wait_ms if self.tool.job else None
        self.gives_up_at = math.inf if wait_ms is None else self.now() + wait_ms
        # "Do not wait" is no reason not to ask: a job at work would then look like one that nobody knows.
        self.asks_until = self.now() + ONE_QUESTION_MS if wait_ms == 0 else self.gives_up_at

    def now(self) -> int:
        return int(self.clock() * 1000)

    def ask(self, function: Callable[[Any], Any], about: Any) -> Generator[Step, Any, Any]:
        """One of the owner's functions that ask the target system."""
        try:
            return (yield Do(function, (about,)))
        except Exception:
            self.could_not_look = True
            raise

    def attempt(self, found: tuple[FoundEffect, ...] | None, total: TotalRead | None) -> Attempt:
        known = None if found is None else tuple(effect.effect_id for effect in found)
        return self.attempt_with(known, total, rules.START_MS)

    def attempt_with(self, known: tuple[str, ...] | None, total: TotalRead | None, start_ms: int) -> Attempt:
        now = self.now()
        self.claimed = Attempt(
            run_id=self.call.context.run_id,
            call_id=self.call.call_id,
            at_ms=max(0, self.read_at - start_ms),
            read_at_ms=self.read_at_store,
            settles_at_ms=rules.settles_at(self.tool, now, start_ms),
            known_effect_ids=known,
            total=total,
        )
        return self.claimed


def _read_back(job: _Job) -> Generator[Step, Any, tuple[FoundEffect, ...] | None]:
    """The effects with this identity, or None if they cannot be read."""
    if job.call.tool.read_back is None:
        return None
    try:
        answer = yield from job.ask(job.call.tool.read_back, copy_json(job.action.identity))
        return rules.check_effects(job.action, job.tool, answer)
    except Exception as exc:  # noqa: BLE001 - it is the owner's code
        _logger.warning("the read-back of %s failed: %s", job.tool.name, type(exc).__name__)
        return None


def _job_status(job: _Job, job_id: str) -> Generator[Step, Any, JobStatus]:
    status = job.call.tool.job_status
    unknown = JobStatus(JobState.UNKNOWN)
    left = job.asks_until - job.now()
    if status is None or left <= 0:
        return unknown
    try:
        ask = status if math.isinf(left) else _limited_status(status, left / 1000)
        answer = yield from job.ask(ask, job_id)
        return rules.check_status(job.tool, job_id, answer) if job.now() < job.asks_until else unknown
    except TimeoutError:
        if not math.isinf(job.gives_up_at):
            job.gives_up_at = job.asks_until = job.now()
    except Exception as exc:  # noqa: BLE001 - it is the owner's code
        _logger.warning("the status of a job of %s failed: %s", job.tool.name, type(exc).__name__)
    return unknown


def _limited_status(status: Callable[[str], Any], seconds: float) -> Callable[[str], Any]:
    """The owner can block before returning an awaitable, or while we await it."""

    async def ask_async(job_id: str) -> Any:
        async with asyncio.timeout(seconds):
            return await status(job_id)

    def ask(job_id: str) -> Any:
        end = time.monotonic() + seconds
        result: Future[Any] = Future()
        context = contextvars.copy_context()

        def run() -> None:
            try:
                result.set_result(context.run(status, job_id))
            except BaseException as exc:  # noqa: BLE001 - the caller receives the owner's exception
                result.set_exception(exc)

        # A blocked lookup must not keep the process alive. Only the caller can update the slot.
        threading.Thread(target=run, daemon=True, name="plotarmor-status").start()
        answer = result.result(timeout=max(0, end - time.monotonic()))
        if inspect.isawaitable(answer):
            return asyncio.wait_for(answer, max(0, end - time.monotonic()))
        return answer

    return ask_async if inspect.iscoroutinefunction(status) else ask


def _meaning(
    job: _Job, claim: Claim, found: tuple[FoundEffect, ...] | None, total: TotalRead | None, read_at: int
) -> rules.Reading:
    if job.tool.total is not None:
        return rules.total_meaning(job.tool, claim, total)
    return rules.meaning(job.action, job.tool, claim, found, read_at)


# --- What is decided ------------------------------------------------------------------------------
# The reasons are recorded, so they name no argument values: the owner may have asked never to store them.


@dataclass(frozen=True, slots=True)
class _Verdict:
    """`slots` are those of this action, for the text that the agent gets with a refusal. `again_in_ms` is
    when it is worth to try again, or None if that would not help."""

    decision: Decision
    reason: str
    record: ActionRecord
    found: tuple[FoundEffect, ...] | None
    result: Any = None
    extra: tuple[str, ...] = ()
    slots: tuple[ActionRecord, ...] = ()
    error_code: str | None = None
    moved: TotalMoved | None = None
    because: str | None = None  # a total cannot show what became of the write
    again_in_ms: int | None = None


_Found = tuple[FoundEffect, ...] | None


def _by(record: ActionRecord) -> str:
    return f"Call {record.attempt.call_id} in run {record.attempt.run_id}"


def _of_this_action(claim: Claim, slots: Iterable[ActionRecord]) -> tuple[ActionRecord, ...]:
    return tuple(slot for slot in slots if slot.action_key == claim.record.action_key)


def _in_doubt(slot: ActionRecord, like: ActionRecord) -> bool:
    same = slot.action_key == like.action_key and slot.content_sha256 == like.content_sha256
    return same and slot.state in rules.OPEN


def _as_shown(moved: TotalMoved | None) -> str:
    return f", as far as {moved.field} shows" if moved else ""


def _done(record: ActionRecord, reading: rules.Reading, at_ms: int) -> ActionRecord:
    return replace(
        record,
        state=ActionState.DONE,
        effect_id=reading.effect.effect_id if reading.effect else None,
        extra_effect_ids=reading.extra_effect_ids,
        confirmed_by=ConfirmedBy.READ_BACK if reading.effect else ConfirmedBy.TOTAL,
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


_SAYS = {
    ConfirmedBy.PERSON: ", as a person has confirmed",
    ConfirmedBy.JOB: ", as the status of its job says",
    ConfirmedBy.TOTAL: ", as a total has shown",
}


def _answer(record: ActionRecord) -> Payload | None:
    """What a repeat gets: the stored result, or what the tool said when it accepted the job. A person who
    has settled the write may have made it by hand, so then that answer is not about it."""
    if record.result is None and record.job is not None and record.confirmed_by is not ConfirmedBy.PERSON:
        return record.job.answer
    return record.result


def _replay(claim: Claim, found: _Found) -> _Verdict:
    record = claim.record
    result, extra = _answer(record), record.extra_effect_ids
    if record.state is ActionState.ACCEPTED:
        reason = f"{_by(record)} has started a job for this write, and nothing says that it failed."
    else:
        reason = f"{_by(record)} made this write{_SAYS.get(record.confirmed_by or ConfirmedBy.RESPONSE, '')}."
    if result is not None and rules.can_replay(result):
        return _Verdict(Decision.REPLAY, reason, record, found, copy_json(result.value), extra)
    if record.state is ActionState.ACCEPTED:
        return _uncertain(claim, found, "its job has not ended, and its answer cannot be given again")
    reason += f" {_lost(result)}"
    slots = _of_this_action(claim, (record, *claim.others))
    return _Verdict(Decision.REFUSE_DONE, reason, record, found, None, extra, slots)


def _found(claim: Claim, found: _Found, reading: rules.Reading) -> _Verdict:
    record, effect, extra = claim.record, reading.effect, reading.extra_effect_ids
    slots = _of_this_action(claim, (_done(record, reading, claim.now_ms), *claim.others))
    if effect is None:
        reason = f"{_by(record)} made this write{_as_shown(reading.moved)}: it moved by exactly this one."
        return _without_result(_Verdict(Decision.REFUSE_DONE, reason, record, found, slots=slots, moved=reading.moved))
    reason = f"{_by(record)} made this write: effect {effect.effect_id} is in the target system."
    if extra:
        reason += f" There are more effects than writes: nobody asked for {', '.join(extra)}."
    if effect.result is None:
        reason += " Its result cannot be rebuilt."
        return _without_result(_Verdict(Decision.REFUSE_DONE, reason, record, found, None, extra, slots))
    return _Verdict(Decision.REPLAY, reason, record, found, effect.result, extra)


def _without_result(verdict: _Verdict) -> _Verdict:
    """The write was found, and not its result. If a job made it, the answer that accepted that job will do."""
    answer = _answer(verdict.record)
    if answer is None or not rules.can_replay(answer):
        return verdict
    return replace(verdict, decision=Decision.REPLAY, result=copy_json(answer.value))


def _conflict(
    claim: Claim, found: _Found, slots: tuple[ActionRecord, ...] = (), moved: TotalMoved | None = None
) -> _Verdict:
    reason = f"{_by(claim.record)} used this action with other content."
    if moved is not None:
        reason += f" It made its write{_as_shown(moved)}."
    return _Verdict(Decision.REFUSE_CONFLICT, reason, claim.record, found, slots=slots, moved=moved)


def _uncertain(claim: Claim, found: _Found, why: str, **more: Any) -> _Verdict:
    if claim.record.attempt.never_settles:
        why = f"the tool answered about something else, and {why}"
    reason = f"{_by(claim.record)} may have made this write: {why}."
    slots = _of_this_action(claim, (claim.record, *claim.others))
    return _Verdict(Decision.REFUSE_UNCERTAIN, reason, claim.record, found, slots=slots, **more)


def _lost(result: Payload | None) -> str:
    if result is None:
        return "Its result was not stored."
    why = {
        PayloadState.REDACTED: "The tool's owner keeps parts of its result out of storage.",
        PayloadState.TOO_LARGE: "Its result is too large to store.",
        PayloadState.NOT_JSON: "Its result is not JSON, so it was not stored.",
    }
    return why.get(result.state, "Its result was not stored.")
