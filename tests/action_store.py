"""What every ActionStore must do. A new store passes when a TestCase with this mixin passes.

    class MyStoreTest(ActionStoreConformance, unittest.TestCase):
        def open(self) -> ActionStore:
            return MyStore(self.place)     # the same data each time, as after a restart

The tests use the clock of the store and wait for SHORT milliseconds a few times. A test that can move
that clock says so in `pass_time`, and then does not depend on how fast the machine is.

`MemoryActionStore` is a second, independent implementation of the interface. The random test compares
every store with it, and the model-based test of the Shield runs on it because it is fast.
"""

from __future__ import annotations

import itertools
import random
import threading
import time
import unittest
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.interfaces import ActionStore
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ExternalAction,
    Payload,
    Settlement,
    TotalRead,
)

NEVER_MS = 2**52
RUN, RESOLVE, WAIT, REPLAY, CONFLICT = ClaimOutcome
CLAIMED, UNCERTAIN, ACCEPTED, DONE, FAILED = ActionState
OPEN = (CLAIMED, UNCERTAIN, ACCEPTED)


class MemoryActionStore:
    """Written from the text of the ActionStore interface, without the code of the Shield."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock  # seconds
        self.rows: dict[tuple[str, str, str], list[ActionRecord]] = {}
        self.targets: dict[tuple[str, str, str], str] = {}
        self.lock = threading.RLock()

    def now(self) -> int:
        return int(self.clock() * 1000) + 1_000_000

    def now_ms(self) -> int:
        return self.now()

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        with self.lock:
            now = self.now()
            place = (action.org_id, action.project_id, action.key)
            rows = self.rows.setdefault(place, [])
            self.targets[place] = action.target_key
            attempt = self.shifted(attempt, now - now_ms)
            new = ActionRecord(*place, 1, 1, CLAIMED, action.tool, action.content_sha256, attempt)
            live = [row for row in rows if row.state is not FAILED]
            same = [row for row in live if row.content_sha256 == action.content_sha256]
            room = len(live) < action.allowed and len(same) < action.allowed_same
            if room or not live:
                for i, row in enumerate(rows):
                    if row.state is FAILED:
                        number = row.attempt_number + 1
                        rows[i] = replace(new, slot=row.slot, attempt_number=number, settlements=row.settlements)
                        return Claim(RUN, rows[i], now)
                rows.append(replace(new, slot=len(rows) + 1))
                return Claim(RUN, rows[-1], now)
            for row in sorted(same, key=lambda row: not row.attempt.never_settles):
                if row.state in (UNCERTAIN, ACCEPTED) or (row.state is CLAIMED and now >= row.attempt.settles_at_ms):
                    return Claim(RESOLVE, row, now, tuple(self._others(row)))
            running = [row for row in same if row.state is CLAIMED]
            if running:
                return Claim(WAIT, running[0], now, tuple(self._others(running[0])))
            found = [row for row in same if row.confirmed_by is ConfirmedBy.READ_BACK]
            last = max(found or same, key=lambda row: (row.finished_at_ms, row.slot)) if same else live[-1]
            return Claim(REPLAY if same else CONFLICT, last, now, tuple(self._others(last)))

    def claim_batch(
        self, actions: tuple[ExternalAction, ...] | list[ExternalAction], attempts: tuple[Attempt, ...] | list[Attempt], now_ms: int
    ) -> tuple[Claim, ...]:
        if len(actions) != len(attempts) or not actions:
            raise ValueError("claim_batch needs the same non-empty number of actions and attempts")
        with self.lock:
            saved_rows = {place: list(rows) for place, rows in self.rows.items()}
            saved_targets = dict(self.targets)
            claims = tuple(self.claim(action, attempt, now_ms) for action, attempt in zip(actions, attempts, strict=True))
            if any(claim.outcome in (RESOLVE, WAIT, CONFLICT) for claim in claims):
                self.rows = saved_rows
                self.targets = saved_targets
                return tuple(
                    replace(claim, outcome=CONFLICT) if claim.outcome is RUN else claim for claim in claims
                )
            return claims

    def shifted(self, attempt: Attempt, by: int) -> Attempt:
        start = attempt.at_ms + by if attempt.read_at_ms is None else attempt.read_at_ms
        return replace(attempt, at_ms=start, read_at_ms=None, settles_at_ms=attempt.settles_at_ms + by)

    def _others(self, record: ActionRecord) -> list[ActionRecord]:
        target = self.targets[record.org_id, record.project_id, record.action_key]
        rows = [
            row for place in sorted(self.rows) if self.targets[place] == target for row in self.rows[place]
        ]
        ours = record.attempt.total
        if ours and ours.key:
            for place, slots in self.rows.items():
                for row in slots if place[:2] == (record.org_id, record.project_id) else ():
                    total = row.attempt.total
                    on_it = total.key in (ours.key, "") if total else row.tool == record.tool
                    since = ours.at_ms - ours.settle_ms
                    if on_it and row.attempt.settles_at_ms >= since and row not in rows:
                        rows.append(row)
        rows.sort(key=lambda row: (row.action_key, row.slot))
        return [row for row in rows if (row.action_key, row.slot) != (record.action_key, record.slot)]

    def _row(self, record: ActionRecord) -> ActionRecord | None:
        rows = self.rows.get((record.org_id, record.project_id, record.action_key), [])
        row = rows[record.slot - 1] if len(rows) >= record.slot else None
        same = row and (row.state, row.attempt_number, row.job) == (record.state, record.attempt_number, record.job)
        return row if same else None

    def _put(self, record: ActionRecord) -> None:
        self.rows[record.org_id, record.project_id, record.action_key][record.slot - 1] = record

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        if record.state not in OPEN:
            raise ValueError("ended")
        with self.lock:
            row = self._row(record)
            if row is None:
                return None
            if row.attempt.settles_at_ms >= NEVER_MS:
                raise ValueError("Only a person can say")
            again = replace(
                row,
                state=CLAIMED,
                attempt_number=row.attempt_number + 1,
                attempt=self.shifted(attempt, self.now() - now_ms),
                finished_at_ms=None,
                job=None,
            )
            self._put(again)
            return again

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        now_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        extra_effect_ids: tuple[str, ...] = (),
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
        settlement: Settlement | None = None,
        job: AcceptedJob | None = None,
    ) -> bool:
        if record.state not in OPEN:
            raise ValueError("ended")
        person = ConfirmedBy.PERSON
        if (confirmed_by is person and settlement is None) or (settlement is not None and result is not None):
            raise ContractError("settlement", "is what one person said, and nothing else")
        if settlement is not None and (state, confirmed_by) != ((DONE, person) if settlement.happened else (FAILED, None)):
            raise ContractError("settlement", "says something else")
        with self.lock:
            now = self.now()
            row = self._row(record)
            if row is None:
                return False
            settles = row.attempt.settles_at_ms
            if settles_at_ms is not None and settles_at_ms - now_ms + now > settles:
                settles = settles_at_ms - now_ms + now
            effective_job = row.job if row.job is not None else job
            ended = replace(
                row,
                state=state,
                attempt=replace(row.attempt, settles_at_ms=settles),
                finished_at_ms=now,
                effect_id=effect_id,
                extra_effect_ids=extra_effect_ids,
                result=result,
                confirmed_by=confirmed_by,
                job=effective_job,
            )
            if settlement is not None:
                over_at = settles - NEVER_MS if settles >= NEVER_MS else settles
                if now < over_at:
                    raise ValueError("The write may still be running")
                known = replace(ended.attempt, settles_at_ms=over_at)
                ended = replace(ended, attempt=known, settlements=(*row.settlements, settlement))
            if state is FAILED and settlement is None and row.attempt.settles_at_ms >= NEVER_MS:
                raise ValueError("Only a person can say")
            for other in self._others(row) if effect_id else ():
                if other.effect_id != effect_id:
                    continue
                if confirmed_by not in (ConfirmedBy.RESPONSE, ConfirmedBy.JOB):
                    return False
                if other.confirmed_by is not ConfirmedBy.READ_BACK or other.finished_at_ms < row.attempt.at_ms:
                    ended = replace(ended, effect_id=None)
                else:
                    nothing: dict[str, Any] = {"effect_id": None, "result": None, "confirmed_by": None}
                    self._put(replace(other, state=UNCERTAIN, extra_effect_ids=(), **nothing))
            if effective_job is not None:
                for place, slots in self.rows.items():
                    if place[:2] != (row.org_id, row.project_id):
                        continue
                    for other in slots:
                        if other == row or other.tool != row.tool:
                            continue
                        if other.job and other.job.job_id == effective_job.job_id:
                            self._put(replace(other, job=replace(other.job, shared=True)))
                            ended = replace(ended, job=replace(effective_job, shared=True))
            self._put(ended)
            return True

    def find(self, org_id: str, project_id: str, action_key: str) -> tuple[ActionRecord, ...]:
        with self.lock:
            return tuple(self.rows.get((org_id, project_id, action_key), ()))


def action(order: str = "order-1", amount: int = 5_000, **changes: Any) -> ExternalAction:
    base = ExternalAction(
        "org-1", "project-1", "task:1", "create_refund", {"order_id": order}, {"amount_minor": amount}
    )
    return replace(base, **changes)


NOW = 50_000  # what the clock of the caller says in every test. It means nothing to the store
LONG = 3_600_000


def attempt(call_id: str = "call-1", lasts: int = LONG, **changes: Any) -> Attempt:
    return replace(Attempt("run-1", call_id, NOW, NOW + lasts, ()), **changes)


class ActionStoreConformance:
    """See the top of this file."""

    SHORT = 1_000

    def open(self) -> ActionStore:
        raise NotImplementedError

    def pass_time(self, ms: int) -> None:
        time.sleep(ms / 1000)

    def setUp(self: Any) -> None:
        self.store = self.open()

    def claim(self: Any, of: ExternalAction, by: Attempt | None = None) -> Claim:
        return self.store.claim(of, by or attempt(), NOW)

    def slots(self, of: ExternalAction) -> list[ActionRecord]:
        return list(self.open().find(of.org_id, of.project_id, of.key))

    # --- claim, one test for each row ---

    def test_a_new_action_runs_once_its_claim_is_stored(self: Any) -> None:
        claim = self.claim(action(), attempt(at_ms=NOW - 30, lasts=100))
        self.assertIs(claim.outcome, RUN)
        record = claim.record
        self.assertEqual((record.slot, record.attempt_number, record.state), (1, 1, CLAIMED))
        self.assertEqual(self.slots(action()), [record])
        # The times of the caller are now by the clock of the store. The lengths are the same.
        self.assertEqual(record.attempt.at_ms, claim.now_ms - 30)
        self.assertEqual(record.attempt.settles_at_ms, claim.now_ms + 100)

    def test_a_settle_time_that_never_comes_stays_until_a_person_ends_it(self: Any) -> None:
        """`Attempt` says what it means. It goes through `finish` as a time by the clock of the caller."""
        record = self.claim(action(), attempt(lasts=5)).record
        never = NOW + 5 + NEVER_MS
        self.assertTrue(self.store.finish(record, UNCERTAIN, NOW, settles_at_ms=never))
        doubt = self.slots(action())[0]
        self.assertTrue(doubt.attempt.never_settles)
        self.assertLess(abs(doubt.attempt.over_at_ms - record.attempt.settles_at_ms), 5_000)
        self.assertTrue(
            self.store.finish(doubt, DONE, NOW, effect_id="refund-1", confirmed_by=ConfirmedBy.READ_BACK)
        )
        # The read-back guessed, and the answer to another write says that the effect is its own.
        theirs = action(work_id="task:2")
        self.store.finish(self.claim(theirs).record, DONE, NOW, effect_id="refund-1", confirmed_by=ConfirmedBy.RESPONSE)
        doubt = self.slots(action())[0]
        if doubt.state is UNCERTAIN:  # a claim that is made later than the guess does not take it
            self.assertTrue(doubt.attempt.never_settles)
            self.pass_time(10)
            by_ana = Settlement("Ana", "I looked", False, 1)
            self.assertTrue(self.store.finish(doubt, FAILED, NOW, settlement=by_ana))
            self.assertFalse(self.slots(action())[0].attempt.never_settles)

    def test_a_failed_slot_runs_again_even_with_other_content(self: Any) -> None:
        first = self.claim(action()).record
        self.assertTrue(self.store.finish(first, FAILED, NOW))
        again = self.claim(action(amount=1), attempt("call-2"))
        self.assertIs(again.outcome, RUN)
        self.assertEqual((again.record.slot, again.record.attempt_number), (1, 2))
        self.assertEqual(again.record.content_sha256, action(amount=1).content_sha256)
        self.assertIsNone(again.record.finished_at_ms)
        self.assertEqual(self.slots(action()), [again.record])

    def test_a_running_write_makes_a_repeat_wait_and_then_resolve(self: Any) -> None:
        first = self.claim(action(), attempt(lasts=self.SHORT)).record
        waits = self.claim(action(), attempt("call-2"))
        self.assertEqual((waits.outcome, waits.record), (WAIT, first))
        self.pass_time(self.SHORT)
        resolves = self.claim(action(), attempt("call-2"))
        self.assertEqual((resolves.outcome, resolves.record), (RESOLVE, first))
        self.assertGreaterEqual(resolves.now_ms, first.attempt.settles_at_ms)
        self.assertEqual(self.slots(action()), [first])

    def test_the_time_of_day_of_a_caller_means_nothing(self: Any) -> None:
        """A caller whose clock is an hour ahead must not take a running write for lost."""
        self.claim(action(), attempt(lasts=1_000))
        ahead = replace(attempt("call-2"), at_ms=NOW + LONG, settles_at_ms=NOW + LONG + 1_000)
        self.assertIs(self.store.claim(action(), ahead, NOW + LONG).outcome, WAIT)

    def test_a_free_slot_is_used_before_an_uncertain_write_is_resolved(self: Any) -> None:
        """Two are wanted, so one more may be made whether or not the first one happened."""
        twice = action(allowed=2, allowed_same=2)
        first = self.claim(twice).record
        self.assertTrue(self.store.finish(first, UNCERTAIN, NOW))
        second = self.claim(twice, attempt("call-2"))
        self.assertEqual((second.outcome, second.record.slot), (RUN, 2))
        claim = self.claim(twice, attempt("call-3"))
        self.assertEqual((claim.outcome, claim.record), (RESOLVE, self.slots(twice)[0]))
        self.assertEqual(claim.others, (second.record,))
        self.assertIs(claim.record.state, UNCERTAIN)
        self.assertGreaterEqual(claim.record.finished_at_ms, first.attempt.at_ms)

    def test_an_uncertain_end_moves_the_settle_time_only_to_later(self: Any) -> None:
        for order, settles_at_ms, later in (("order-1", NOW + 10, 0), ("order-2", NOW + 10_000, 9_000)):
            first = self.claim(action(order), attempt(lasts=1_000)).record
            self.assertTrue(self.store.finish(first, UNCERTAIN, NOW, settles_at_ms=settles_at_ms))
            moved = self.slots(action(order))[0].attempt.settles_at_ms - first.attempt.settles_at_ms
            self.assertTrue(later <= moved < later + 1_000, moved)

    def test_other_content_uses_a_free_slot_and_is_a_conflict_without_one(self: Any) -> None:
        self.claim(action(allowed=2))
        second = self.claim(action(amount=1, allowed=2), attempt("call-2"))
        self.assertEqual((second.outcome, second.record.slot), (RUN, 2))
        third = self.claim(action(amount=2, allowed=2), attempt("call-3"))
        self.assertIs(third.outcome, CONFLICT)
        self.assertEqual(len(self.slots(action())), 2)

    def test_content_that_nobody_asked_for_does_not_get_a_free_slot(self: Any) -> None:
        """The requests ask for 5 twice. The first 5 is uncertain, and the agent tries again with 6."""
        five, six = action(amount=5, allowed=2, allowed_same=2), action(amount=6, allowed=2, allowed_same=0)
        first = self.claim(five).record
        self.assertTrue(self.store.finish(first, UNCERTAIN, NOW))
        self.assertIs(self.claim(six, attempt("call-2")).outcome, CONFLICT)

    def test_the_first_write_goes_through_also_when_nobody_asked_for_it(self: Any) -> None:
        nobody = action(amount=6, allowed=2, allowed_same=0)
        self.assertIs(self.claim(nobody).outcome, RUN)
        self.assertIs(self.claim(nobody, attempt("call-2")).outcome, WAIT)

    def test_a_repeat_does_not_take_the_slot_of_other_content(self: Any) -> None:
        """The requests ask for 5 once and for 3 once. A second 5 is a repeat, not the 3."""
        five, three = (action(amount=amount, allowed=2, allowed_same=1) for amount in (5, 3))
        first = self.claim(five).record
        self.assertTrue(self.store.finish(first, DONE, NOW, confirmed_by=ConfirmedBy.RESPONSE))
        self.assertIs(self.claim(five, attempt("call-2")).outcome, REPLAY)
        second = self.claim(three, attempt("call-3")).record
        self.assertTrue(self.store.finish(second, FAILED, NOW))
        self.assertIs(self.claim(five, attempt("call-4")).outcome, REPLAY)
        self.assertIs(self.claim(three, attempt("call-5")).outcome, RUN)

    def test_a_done_action_is_replayed_with_the_one_that_finished_last(self: Any) -> None:
        twice = action(allowed=2, allowed_same=2)
        records = [self.claim(twice, attempt(call)).record for call in ("call-1", "call-2")]
        for record in reversed(records):
            result = Payload.of({"id": record.slot, "text": "é ✓", "list": [1, None, 2.5]})
            by = {"effect_id": f"e{record.slot}", "result": result, "confirmed_by": ConfirmedBy.RESPONSE}
            self.assertTrue(self.store.finish(record, DONE, NOW, **by))
            self.pass_time(5)
        claim = self.claim(twice, attempt("call-3"))
        self.assertEqual((claim.outcome, claim.record.slot, claim.record.effect_id), (REPLAY, 1, "e1"))
        self.assertEqual(claim.record.result.value, {"id": 1, "text": "é ✓", "list": [1, None, 2.5]})

    def test_a_result_that_a_read_back_found_is_replayed_first(self: Any) -> None:
        twice = action(allowed=2, allowed_same=2)
        for call, by in (("call-1", ConfirmedBy.READ_BACK), ("call-2", ConfirmedBy.RESPONSE)):
            record = self.claim(twice, attempt(call)).record
            self.assertTrue(self.store.finish(record, DONE, NOW, effect_id=call, confirmed_by=by))
            self.pass_time(5)
        self.assertEqual(self.claim(twice, attempt("call-3")).record.effect_id, "call-1")

    def test_fewer_allowed_than_before_starts_nothing_new(self: Any) -> None:
        for call in ("call-1", "call-2"):
            self.claim(action(allowed=2, allowed_same=2), attempt(call))
        self.assertIs(self.claim(action(allowed=1), attempt("call-3")).outcome, WAIT)

    def test_batch_claims_are_atomic_in_fixed_order(self: Any) -> None:
        finished = self.claim(action()).record
        self.assertTrue(self.store.finish(finished, DONE, NOW, confirmed_by=ConfirmedBy.RESPONSE))
        clear = action("order-2")
        conflict = action(amount=1)
        claims = self.store.claim_batch((clear, conflict), (attempt("call-2"), attempt("call-3")), NOW)
        self.assertEqual([claim.outcome for claim in claims], [CONFLICT, CONFLICT])
        self.assertEqual(self.slots(clear), [])


    def test_retry_succeeds_for_one_of_two(self: Any) -> None:
        first = self.claim(action()).record
        second = self.store.retry(first, attempt("call-2", known_effect_ids=("old",)), NOW)
        self.assertEqual((second.state, second.slot, second.attempt_number), (CLAIMED, 1, 2))
        self.assertEqual(second.attempt.known_effect_ids, ("old",))
        self.assertIsNone(self.store.retry(first, attempt("call-3"), NOW))
        self.assertEqual(self.slots(action()), [second])

    def test_a_late_finish_changes_nothing(self: Any) -> None:
        first = self.claim(action()).record
        second = self.store.retry(first, attempt("call-2"), NOW)
        done = {"confirmed_by": ConfirmedBy.RESPONSE}
        self.assertFalse(self.store.finish(first, DONE, NOW, **done))
        self.assertTrue(self.store.finish(second, DONE, NOW, **done))
        self.assertFalse(self.store.finish(second, UNCERTAIN, NOW))
        self.assertIs(self.slots(action())[0].state, DONE)

    def test_a_slot_that_became_uncertain_has_moved_on(self: Any) -> None:
        first = self.claim(action()).record
        self.assertTrue(self.store.finish(first, UNCERTAIN, NOW))
        self.assertIsNone(self.store.retry(first, attempt("call-2"), NOW))
        self.assertIsNotNone(self.store.retry(self.slots(action())[0], attempt("call-2"), NOW))

    def test_an_ended_slot_cannot_be_finished_or_retried(self: Any) -> None:
        first = self.claim(action()).record
        with self.assertRaises(ContractError):
            self.store.finish(first, CLAIMED, NOW)
        self.assertTrue(self.store.finish(first, FAILED, NOW))
        failed = self.slots(action())[0]
        with self.assertRaises(ValueError):
            self.store.finish(failed, DONE, NOW, confirmed_by=ConfirmedBy.RESPONSE)
        with self.assertRaises(ValueError):
            self.store.retry(failed, attempt("call-2"), NOW)

    # --- jobs ---

    def test_an_accepted_job_is_in_doubt_until_it_ends(self: Any) -> None:
        job = AcceptedJob("job-1", Payload.of({"job_id": "job-1"}))
        first = self.claim(action()).record
        self.assertTrue(self.store.finish(first, ACCEPTED, NOW, job=job))
        accepted = self.slots(action())[0]
        self.assertEqual((accepted.state, accepted.job), (ACCEPTED, job))
        self.assertIsNotNone(accepted.finished_at_ms)
        for same, outcome in ((action(), RESOLVE), (action(amount=1), CONFLICT)):
            claim = self.claim(same, attempt("call-2"))
            self.assertEqual((claim.outcome, claim.record), (outcome, accepted))
        self.assertTrue(self.store.finish(accepted, UNCERTAIN, NOW))  # nobody can tell, and the job is kept
        self.assertFalse(self.store.finish(accepted, DONE, NOW, confirmed_by=ConfirmedBy.JOB))
        doubt = self.slots(action())[0]
        self.assertEqual((doubt.state, doubt.job), (UNCERTAIN, job))
        self.assertTrue(self.store.finish(doubt, FAILED, NOW))
        again = self.claim(action(), attempt("call-3"))
        self.assertEqual((again.outcome, again.record.attempt_number, again.record.job), (RUN, 2, None))

    def test_only_the_same_tool_in_the_same_project_shares_job_ids(self: Any) -> None:
        ours = action()
        job = AcceptedJob("job-1", Payload.of(None))
        for other in (ours, action(org_id="org-2"), action(project_id="other"), action(tool="other")):
            self.assertTrue(self.store.finish(self.claim(other).record, ACCEPTED, NOW, job=job))
        [first] = self.slots(ours)
        self.assertFalse(first.job.shared)
        theirs = action("order-2")
        self.assertTrue(self.store.finish(self.claim(theirs).record, ACCEPTED, NOW, job=job))
        self.assertFalse(self.store.finish(first, FAILED, NOW))
        second = self.slots(theirs)[0]
        self.assertTrue(second.job.shared)
        self.assertIsNotNone(self.store.retry(second, attempt("again"), NOW))
        self.assertTrue(self.slots(ours)[0].job.shared)

    def test_another_try_forgets_the_job(self: Any) -> None:
        first = self.claim(action()).record
        job = AcceptedJob("job-1", Payload.of(None))
        self.assertTrue(self.store.finish(first, ACCEPTED, NOW, job=job))
        self.assertIsNone(self.store.retry(first, attempt("call-2"), NOW))
        again = self.store.retry(self.slots(action())[0], attempt("call-2"), NOW)
        self.assertEqual((again.state, again.job, again.finished_at_ms), (CLAIMED, None, None))

    # --- a person ---

    def test_the_word_of_a_person_is_stored_whole_or_not_at_all(self: Any) -> None:
        said_no = Settlement("Ana", "Not in the dashboard.", False, NOW)
        for more in (
            {},  # done by a person, and nobody says who
            {"settlement": said_no},
            {"settlement": replace(said_no, happened=True), "result": Payload.of({"refund_id": "refund-1"})},
        ):
            with self.subTest(more):
                record = self.store.claim(action(), attempt(lasts=0), NOW).record
                with self.assertRaises(ContractError):
                    self.store.finish(record, DONE, NOW, confirmed_by=ConfirmedBy.PERSON, **more)
                (stored,) = self.store.find(record.org_id, record.project_id, record.action_key)
                self.assertEqual((stored.state, stored.settlements), (record.state, ()))

    def test_a_person_settles_a_write_that_is_over(self: Any) -> None:
        says = Settlement("Ana", "I looked", False, 1)
        first = self.claim(action(), attempt(lasts=self.SHORT)).record
        with self.assertRaisesRegex(ValueError, "still be running"):
            self.store.finish(first, FAILED, NOW, settlement=says)
        self.assertEqual(self.slots(action()), [first])
        self.pass_time(self.SHORT)
        self.assertTrue(self.store.finish(first, FAILED, NOW, settlement=says))
        # The next write in this slot does not wipe out who opened it.
        again = self.claim(action(), attempt("call-2", lasts=0)).record
        self.assertEqual((again.state, again.settlements), (CLAIMED, (says,)))
        third = self.store.retry(again, attempt("call-3", lasts=0), NOW)
        done = replace(says, happened=True)
        by = {"confirmed_by": ConfirmedBy.PERSON, "effect_id": "e1", "settlement": done}
        self.assertTrue(self.store.finish(third, DONE, NOW, **by))
        self.assertEqual(self.slots(action())[0].settlements, (says, done))

    def test_only_a_person_ends_a_write_that_never_settles_as_failed(self: Any) -> None:
        """Both ways to make the write again are closed, also for a caller that hides the mark or has an
        earlier time. An effect that is found ends it as well: then nothing is made again."""
        for order in ("order-1", "order-2"):
            first = self.claim(action(order), attempt(lasts=0)).record
            self.assertTrue(self.store.finish(first, UNCERTAIN, NOW, settles_at_ms=NOW + NEVER_MS))
            doubt = self.slots(action(order))[0]
            self.assertTrue(doubt.attempt.never_settles)
            hidden = replace(doubt, attempt=replace(doubt.attempt, settles_at_ms=0))
            for record in (doubt, hidden):
                with self.assertRaisesRegex(ValueError, "Only a person can say"):
                    self.store.retry(record, attempt("call-2"), NOW)
                with self.assertRaisesRegex(ValueError, "Only a person can say"):
                    self.store.finish(record, FAILED, NOW, settles_at_ms=NOW)
            self.assertEqual(self.slots(action(order)), [doubt])
            self.assertIs(self.claim(action(order), attempt("call-2")).outcome, RESOLVE)
        self.pass_time(5)
        by = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.READ_BACK}
        self.assertTrue(self.store.finish(doubt, DONE, NOW, **by))
        doubt = self.slots(action())[0]
        self.assertTrue(self.store.finish(doubt, FAILED, NOW, settlement=Settlement("Ana", "I looked", False, 1)))
        self.assertIs(self.claim(action(), attempt("call-3")).outcome, RUN)

    # --- one effect, one slot ---

    def two_works(self: Any) -> tuple[ExternalAction, ExternalAction, list[ActionRecord]]:
        ours, theirs = action(), action(work_id="task:2")
        return ours, theirs, [self.claim(each).record for each in (ours, theirs)]

    def test_a_read_back_cannot_give_one_effect_to_two_slots(self: Any) -> None:
        ours, theirs, (first, second) = self.two_works()
        read = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.READ_BACK}
        self.assertTrue(self.store.finish(first, DONE, NOW, extra_effect_ids=("refund-2",), **read))
        self.assertFalse(self.store.finish(second, DONE, NOW, **read))
        self.assertEqual(self.slots(theirs), [second])
        self.assertEqual(self.slots(ours)[0].extra_effect_ids, ("refund-2",))

    def test_the_answer_of_the_tool_takes_an_effect_from_a_read_back(self: Any) -> None:
        ours, theirs, (first, second) = self.two_works()
        read = {"effect_id": "refund-1", "result": Payload.of(1), "confirmed_by": ConfirmedBy.READ_BACK}
        self.assertTrue(self.store.finish(first, DONE, NOW, **read))
        said = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.RESPONSE}
        self.assertTrue(self.store.finish(second, DONE, NOW, **said))
        self.assertEqual(self.slots(theirs)[0].effect_id, "refund-1")
        guessed = self.slots(ours)[0]
        self.assertEqual((guessed.state, guessed.effect_id, guessed.result), (UNCERTAIN, None, None))
        self.assertIs(self.claim(ours).outcome, RESOLVE)

    def test_the_status_of_a_job_takes_an_effect_from_a_read_back_too(self: Any) -> None:
        ours, theirs, (first, second) = self.two_works()
        self.assertTrue(
            self.store.finish(first, DONE, NOW, effect_id="refund-1", confirmed_by=ConfirmedBy.READ_BACK)
        )
        self.assertTrue(self.store.finish(second, DONE, NOW, effect_id="refund-1", confirmed_by=ConfirmedBy.JOB))
        self.assertEqual(self.slots(theirs)[0].effect_id, "refund-1")
        self.assertIs(self.slots(ours)[0].state, UNCERTAIN)

    def test_the_answer_takes_no_effect_from_a_slot_that_was_finished_before(self: Any) -> None:
        """Nobody can have taken our effect for theirs before we made it. So the system uses its ids again."""
        ours, theirs = action(), action(work_id="task:2")
        read = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.READ_BACK}
        self.assertTrue(self.store.finish(self.claim(ours).record, DONE, NOW, **read))
        self.pass_time(self.SHORT)
        second = self.claim(theirs).record
        said = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.RESPONSE}
        self.assertTrue(self.store.finish(second, DONE, NOW, **said))
        self.assertEqual((self.slots(ours)[0].state, self.slots(ours)[0].effect_id), (DONE, "refund-1"))
        self.assertEqual((self.slots(theirs)[0].state, self.slots(theirs)[0].effect_id), (DONE, None))

    def test_two_answers_with_one_effect_are_one_effect(self: Any) -> None:
        ours, theirs, (first, second) = self.two_works()
        said = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.RESPONSE}
        self.assertTrue(self.store.finish(first, DONE, NOW, **said))
        self.assertTrue(self.store.finish(second, DONE, NOW, **said))
        self.assertEqual(self.slots(ours)[0].effect_id, "refund-1")
        self.assertEqual((self.slots(theirs)[0].state, self.slots(theirs)[0].effect_id), (DONE, None))

    # --- totals ---

    def total(self: Any, key: str = "balance", at_ms: int | None = None) -> TotalRead:
        value = None if key == "" else 10.0
        return TotalRead(key, value, 1.0, self.store.now_ms() if at_ms is None else at_ms, 200)

    def test_the_time_of_the_store_never_goes_back(self: Any) -> None:
        times = [self.store.now_ms()]
        times.append(self.claim(action()).now_ms)
        self.pass_time(5)
        times.append(self.store.now_ms())
        self.assertEqual(times, sorted(times))
        self.assertGreaterEqual(times[2], times[0] + 5)

    def test_keeps_the_total_as_it_was_read(self: Any) -> None:
        total = self.total()
        self.pass_time(5)
        claim = self.claim(action(), attempt(total=total))
        self.assertEqual(claim.record.attempt.total, total)  # its time is the store's already
        again = self.store.retry(claim.record, attempt("call-2", total=self.total()), NOW)
        self.assertGreater(again.attempt.total.at_ms, total.at_ms)
        self.assertEqual(self.slots(action()), [again])

    def test_names_every_slot_that_can_have_moved_the_total_since(self: Any) -> None:
        def write(order: str, key: str | None, lasts: int = LONG, **changes: Any) -> ActionRecord:
            total = None if key is None else self.total(key)
            return self.claim(action(order, **changes), attempt(lasts=lasts, total=total)).record

        write("order-0", "balance", lasts=0)  # over long enough before our total was read
        self.pass_time(205)
        write("order-1", "balance")
        same = [write("order-2", "balance"), write("order-3", ""), write("order-4", "balance", tool="charge")]
        same.append(write("order-7", None))  # the same tool, before its owner declared a total
        write("order-5", "stock")
        write("order-6", "balance", org_id="org-2")
        write("order-8", None, tool="send_email")
        claim = self.claim(action("order-1"), attempt("call-2", total=self.total()))
        self.assertIs(claim.outcome, WAIT)
        self.assertEqual({r.action_key for r in claim.others}, {r.action_key for r in same})
        # Without a total of its own, a slot has nothing to compare.
        self.assertEqual(self.claim(action("order-3"), attempt("call-3")).others, ())

    def test_a_slot_that_was_over_in_the_same_millisecond_counts(self: Any) -> None:
        theirs = self.claim(action("order-2"), attempt(lasts=0, total=self.total())).record
        over = theirs.attempt.settles_at_ms + 200  # and our reading can be so far behind
        for order, at_ms, others in (("order-3", over, (theirs,)), ("order-4", over + 1, ())):
            self.claim(action(order), attempt(lasts=0, total=self.total(at_ms=at_ms)))
            claim = self.claim(action(order), attempt("call-2", lasts=0))
            self.assertEqual([o for o in claim.others if o.action_key == theirs.action_key], list(others))

    # --- scope ---

    def test_names_the_slots_of_other_work_on_the_same_thing(self: Any) -> None:
        self.claim(action(), attempt(lasts=self.SHORT))
        other_work = self.claim(action(work_id="task:2", amount=7), attempt("call-2")).record
        for elsewhere in ({"org_id": "org-2"}, {"project_id": "project-2"}, {"tool": "send_email"}):
            self.claim(action(work_id="task:3", **elsewhere), attempt("call-3"))
        self.claim(action("order-2"), attempt("call-4"))
        for outcome in (WAIT, RESOLVE):
            claim = self.claim(action(), attempt("call-5"))
            self.assertEqual((claim.outcome, claim.others), (outcome, (other_work,)))
            conflict = self.claim(action(amount=1), attempt("call-6"))
            self.assertEqual((conflict.outcome, len(conflict.others)), (CONFLICT, 1))
            self.pass_time(self.SHORT)
        self.assertTrue(self.store.finish(claim.record, DONE, NOW, confirmed_by=ConfirmedBy.RESPONSE))
        replay = self.claim(action(), attempt("call-7"))
        self.assertEqual((replay.outcome, replay.others), (REPLAY, (other_work,)))

    def test_tenants_projects_tools_work_and_orders_are_apart(self: Any) -> None:
        changes: list[dict[str, Any]] = [
            {}, {"org_id": "org-2"}, {"project_id": "project-2"}, {"work_id": "task:2"},
            {"tool": "send_email"}, {"identity": {"order_id": "order-2"}},
        ]  # fmt: skip
        for change in changes:
            claim = self.claim(action(**change))
            self.assertIs(claim.outcome, RUN, change)
            self.assertEqual(self.slots(action(**change)), [claim.record])
        self.assertEqual(list(self.store.find("org-2", "project-1", action().key)), [])

    # --- at the same time ---

    def test_many_threads_get_as_many_slots_as_allowed(self: Any) -> None:
        got: list[Claim] = []
        gate = threading.Barrier(16)

        def claims(i: int) -> None:
            store = self.store if i % 2 else self.open()
            gate.wait()
            got.append(store.claim(action(allowed=3, allowed_same=3), attempt(f"call-{i}"), NOW))

        run_threads(claims, 16)
        self.assertEqual(len(got), 16)
        self.assertEqual(sorted(c.record.slot for c in got if c.outcome is RUN), [1, 2, 3])
        self.assertEqual({c.outcome for c in got}, {RUN, WAIT})

    def test_one_of_many_threads_gets_an_effect(self: Any) -> None:
        records = [self.claim(action(work_id=f"task:{i}"), attempt()).record for i in range(8)]
        gate, got = threading.Barrier(8), []

        def finishes(i: int) -> None:
            gate.wait()
            read = {"effect_id": "refund-1", "confirmed_by": ConfirmedBy.READ_BACK}
            got.append(self.store.finish(records[i], DONE, NOW, **read))

        run_threads(finishes, 8)
        self.assertEqual(sorted(got), [False] * 7 + [True])

    # --- against the second implementation ---

    def test_any_sequence_of_steps_ends_as_in_the_model(self: Any) -> None:
        """Attempts settle at once or not at all, so the difference between the two clocks does not
        matter."""
        rng, steps = random.Random(20261228), itertools.count()
        model = MemoryActionStore(lambda: next(steps) / 1000)
        orders = [
            action(order, amount, work_id=work, allowed=allowed, allowed_same=same)
            for order in ("order-1", "order-2")
            for work in ("task:1", "task:2")
            for amount in (1, 2)
            for allowed, same in ((1, 1), (2, 1), (2, 2), (3, 2), (2, 0))
        ]
        seen: list[tuple[ActionRecord, ActionRecord]] = []
        for step in range(500):
            try_ = attempt(f"call-{step}", rng.choice((0, LONG)))
            what = rng.random()
            of = rng.choice(orders)
            open_ones = [pair for pair in seen if pair[0].state in OPEN][-6:]
            if what < 0.4 or not open_ones:
                claims = [store.claim(of, try_, NOW) for store in (self.store, model)]
                self.assertEqual(claims[0].outcome, claims[1].outcome, f"step {step}")
                pairs = [(c.record, *c.others) for c in claims]
            else:
                ours, theirs = rng.choice(open_ones)
                if what < 0.55:
                    pairs = [(self.store.retry(ours, try_, NOW),), (model.retry(theirs, try_, NOW),)]
                else:
                    state = rng.choice((DONE, DONE, UNCERTAIN, ACCEPTED, FAILED))
                    more: dict[str, Any] = {"settles_at_ms": NOW + rng.choice((0, LONG))}
                    if state is DONE:
                        by = rng.choice(list(ConfirmedBy))
                        more = {"effect_id": f"effect-{rng.randrange(8)}", "confirmed_by": by}
                        if by is ConfirmedBy.PERSON:
                            more["settlement"] = Settlement("Ana", "I looked", True, 1)
                    if state is ACCEPTED:
                        more["job"] = AcceptedJob(f"job-{step}", Payload.of({"job_id": f"job-{step}"}))
                    done = [finished(self.store, ours, state, more), finished(model, theirs, state, more)]
                    self.assertEqual(done[0], done[1], f"step {step}")
                    self.pass_time(2)  # so that both stores agree on which one finished last
                    place = (ours.org_id, ours.project_id, ours.action_key)
                    pairs = [tuple(self.store.find(*place)), tuple(model.find(*place))]
            self.assertEqual([timeless(r) for r in pairs[0]], [timeless(r) for r in pairs[1]], f"step {step}")
            seen += [pair for pair in zip(*pairs, strict=True) if pair[0]]


def run_threads(work: Callable[[int], None], count: int) -> None:
    threads = [threading.Thread(target=work, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def finished(store: ActionStore, record: ActionRecord, state: ActionState, more: dict[str, Any]) -> bool:
    """False also for a person who looks too early."""
    try:
        return store.finish(record, state, NOW, **more)
    except ValueError as exc:
        if "still be running" not in str(exc):
            raise
        return False


def timeless(record: ActionRecord | None) -> Any:
    """The record without what depends on the clock of its store. What is left of the settle time is
    whether it is far away."""
    if record is None:
        return None
    data = record.to_dict()
    data["finished_at_ms"] = data["finished_at_ms"] is not None
    data["attempt"]["settles_at_ms"] = (
        data["attempt"]["settles_at_ms"] - data["attempt"].pop("at_ms") > LONG / 2
    )
    return data


class MemoryActionStoreTest(ActionStoreConformance, unittest.TestCase):
    def setUp(self) -> None:
        self.seconds = 0.0
        self.memory = MemoryActionStore(lambda: self.seconds)
        super().setUp()

    def open(self) -> ActionStore:
        return self.memory

    def pass_time(self, ms: int) -> None:
        self.seconds += ms / 1000
