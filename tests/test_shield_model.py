"""The Shield in thousands of small worlds, and proof that these worlds find a Shield that is wrong.

    python -m tests.test_shield_model 0 2000000      # the long run: seeds from, to

A failing seed is a scenario that can be run again: `Scenario(seed).run()`, and `world.trace` tells
what happened in it.
"""

from __future__ import annotations

import logging
import multiprocessing
import sys
import tempfile
import time
import unittest
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.interfaces import JobState, Next
from plotarmor.schema import ActionRecord, ActionState, Attempt, Claim, ClaimOutcome, ExternalAction
from plotarmor.shield import SqliteActionStore, layer, rules, sqlite
from tests.action_store import MemoryActionStore
from tests.shield_model import SETTLE_MS, Kind, Scenario

COMMITTED = 5_000  # scenarios in each run of the tests
JOBS = Kind(job=True, works=3, allowed=2)
TOTALS = Kind(total=True, works=2, orders=2, mixed=True)  # several tickets and two tools that move one number


class ModelTest(unittest.TestCase):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_batch_items_get_independent_claims(self) -> None:
        store = MemoryActionStore()
        actions = tuple(
            ExternalAction(
                "org-1", "project-1", "task-1", "create_tasks_batch",
                {"customer_id": customer}, {"title": customer.lower()},
            )
            for customer in ("A", "B")
        )
        attempts = tuple(Attempt("run-1", f"call-{customer}", 0, 1_000, ()) for customer in ("A", "B"))
        claims = store.claim_batch(actions, attempts, 0)
        self.assertEqual([claim.outcome for claim in claims], [ClaimOutcome.RUN, ClaimOutcome.RUN])
        self.assertEqual(len({claim.record.action_key for claim in claims}), 2)

    def test_no_second_effect_and_no_refusal_without_a_reason(self) -> None:
        for seed in range(COMMITTED):
            scenario = Scenario(seed)
            problems = scenario.run()
            if problems:
                self.fail(
                    f"seed {seed}: {problems}\n{scenario.world.kind}\n" + "\n".join(scenario.world.trace)
                )

    def test_the_same_when_only_a_total_can_be_read(self) -> None:
        for seed in range(1_000):
            for kind in (
                Kind(total=True, behind=True, coarse=seed % 2 == 0),
                replace(
                    TOTALS, allowed=1 + seed % 3 // 2, behind=seed % 2 == 0, coarse=seed % 5 < 2,
                    odd_numbers=seed % 7 == 0, slow_reads=seed % 3 == 0, partial_writes=seed % 11 == 0,
                    total_of=(7.5, 2e12)[seed % 2], settle_ms=(0, 200)[seed % 5 % 2], back_settle_ms=(0, 2_500)[seed // 2 % 2],
                ),
            ):  # fmt: skip
                self.assertEqual(Scenario(seed, kind).run(), [], f"seed {seed}: {kind}")

    def test_the_same_when_the_tool_only_starts_a_job(self) -> None:
        for seed in range(500):
            for kind in (Kind(job=True), JOBS, replace(JOBS, crashes=False, named=False)):
                self.assertEqual(Scenario(seed, kind).run(), [], f"seed {seed}: {kind}")

    def test_the_same_when_an_answer_is_about_another_order(self) -> None:
        for seed in range(700):
            for kind in (
                Kind(swapped=True), Kind(swapped=True, allowed=2), Kind(swapped=True, works=2, allowed=1 + seed % 2),
                Kind(swapped=True, allowed=2, other_amounts=True), Kind(swapped=True, total=True), Kind(swapped=True, job=True),
                replace(TOTALS, swapped=True), replace(JOBS, swapped=True),
            ):  # fmt: skip
                self.assertEqual(Scenario(seed, kind).run(), [], f"seed {seed}: {kind}")

    def test_the_same_with_the_sqlite_store(self) -> None:
        self.assertEqual(run_with_sqlite(range(30)), [])

    def found(self, kind: Kind, first: int = 0, **scenario: Any) -> str:
        """The problems of the first scenario of this kind that has any. `first` is for a rare one: the seed
        from which to look."""
        for seed in range(first, first + 3_000):
            problems = Scenario(seed, kind, **scenario).run()
            if problems:
                return "\n".join(problems)
        return ""

    # Each of these is a rule that sounds right and is not. If the model did not notice it, a run
    # without problems would prove nothing.

    def test_notices_a_missing_shield(self) -> None:
        class Nothing:
            def __init__(self, *_: Any, **__: Any) -> None: ...

            def handle(self, call: Any) -> Any:
                return (yield Next(call))

        self.assertIn("1 allowed, and there are", self.found(Kind(), shield=Nothing))

    def test_notices_that_a_cancelled_call_settles_too_early(self) -> None:
        """The rule was: an uncertain write settles `settle_ms` after the call ended. But the target
        system does not know that the agent gave up."""

        class Store(MemoryActionStore):
            def finish(self, record: ActionRecord, state: ActionState, now_ms: int, **more: Any) -> bool:
                if state is ActionState.UNCERTAIN:
                    attempt = replace(record.attempt, settles_at_ms=self.now() + SETTLE_MS)
                    self._put(replace(record, state=state, attempt=attempt, finished_at_ms=self.now()))
                    return True
                return super().finish(record, state, now_ms, **more)

        self.assertIn("1 allowed, and there are", self.found(Kind(crashes=False), store=Store))

    def test_notices_a_write_that_starts_after_its_claim_ran_out(self) -> None:
        with mock.patch.object(rules, "may_start", lambda *_: True):
            self.assertIn("1 allowed, and there are", self.found(Kind(crashes=False)))

    def test_notices_a_read_that_started_too_early(self) -> None:
        meaning = rules.meaning
        with mock.patch.object(rules, "meaning", lambda a, t, c, f, _: meaning(a, t, c, f, c.now_ms)):
            self.assertIn("1 allowed, and there are", self.found(Kind(crashes=False)))

    def test_notices_a_refund_of_another_ticket_taken_for_ours(self) -> None:
        """The rule was: only the other slots of the same action explain an effect."""

        class Store(MemoryActionStore):
            def _others(self, record: ActionRecord) -> list[ActionRecord]:
                return [o for o in super()._others(record) if o.action_key == record.action_key]

        self.assertTrue(self.found(Kind(works=2), store=Store))

    def test_notices_one_effect_in_two_slots(self) -> None:
        class Store(MemoryActionStore):
            def finish(self, record: ActionRecord, *args: Any, **more: Any) -> bool:
                with mock.patch.object(self, "_others", return_value=[]):
                    return super().finish(record, *args, **more)

        self.assertIn("the store counts", self.found(Kind(works=2), store=Store))

    def test_notices_a_wanted_refund_that_is_held_back(self) -> None:
        """The rule was: an uncertain write is resolved before a free slot is used."""

        class Store(MemoryActionStore):
            def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
                for row in self.find(action.org_id, action.project_id, action.key):
                    if row.state is ActionState.UNCERTAIN:
                        return Claim(ClaimOutcome.RESOLVE, row, self.now(), tuple(self._others(row)))
                return super().claim(action, attempt, now_ms)

        self.assertIn("and got an old one", self.found(Kind(allowed=2), store=Store))

    def test_notices_an_answer_while_another_write_is_still_in_doubt(self) -> None:
        """The first of two happened, and the second got lost. An agent that saw the first asks for one
        more. The Shield finds the first, and must go on to the second before it answers."""
        with mock.patch.object(layer, "_in_doubt", lambda *_: False):
            self.assertIn("and got an old one", self.found(Kind(allowed=2)))

    def test_notices_a_step_of_another_write_taken_for_ours(self) -> None:
        """The rule was: the total moved by our step, so our write happened."""
        meaning = rules.total_meaning
        alone = mock.patch.object(rules, "total_meaning", lambda t, c, now: meaning(t, replace(c, others=()), now))
        with alone:
            self.assertIn("as done", self.found(TOTALS))

    def test_notices_a_finished_write_that_a_copy_does_not_show_yet(self) -> None:
        """The rule was: another write is over when its answer is there."""
        shown_at = rules._shown_at
        at_once = mock.patch.object(
            rules, "_shown_at", lambda slot, first: slot.finished_at_ms or shown_at(slot, first)
        )
        with at_once:
            self.assertNotEqual(self.found(replace(TOTALS, behind=True)), "")

    def test_notices_another_write_in_the_same_millisecond(self) -> None:
        shown_at = rules._shown_at
        with mock.patch.object(rules, "_shown_at", lambda slot, first: shown_at(slot, first) - 1):
            self.assertIn("as done", self.found(Kind(total=True, allowed=2, coarse=True, settle_ms=0)))

    def test_notices_a_first_reading_that_misses_an_earlier_write(self) -> None:
        """The rule was: another write is over when its own tool says so."""
        shown_at = rules._shown_at
        kind = replace(TOTALS, behind=True, coarse=True, back_settle_ms=0)
        with mock.patch.object(rules, "_shown_at", lambda slot, first: shown_at(slot, replace(first, settle_ms=0))):
            self.assertIn("2 effects of 1", self.found(kind, first=2_000))

    def test_notices_a_second_reading_that_is_older_than_the_first(self) -> None:
        meaning = rules.total_meaning

        def in_any_order(tool: Any, claim: Claim, now: Any) -> rules.Reading:
            record = claim.record
            if record.finished_at_ms is not None:
                record = replace(record, finished_at_ms=0)
            return meaning(tool, replace(claim, record=record), now)

        with mock.patch.object(rules, "total_meaning", in_any_order):
            self.assertIn("as done", self.found(replace(TOTALS, slow_reads=True, back_settle_ms=0), first=2_400))

    def test_notices_a_step_that_is_only_nearly_ours(self) -> None:
        """The rule was: equal but for the rounding of binary fractions, which grow with the number."""
        meaning = rules.total_meaning

        def nearly(tool: Any, claim: Claim, now: Any) -> rules.Reading:
            first = claim.record.attempt.total
            if first and first.value and now and now.value:
                ours = first.value + (first.step or 0)
                now = replace(now, value=ours) if abs(now.value - ours) <= 1e-9 * now.value else now
            return meaning(tool, claim, now)

        with mock.patch.object(rules, "total_meaning", nearly):
            self.assertIn("as done", self.found(Kind(total=True, partial_writes=True, total_of=2e12)))

    def test_notices_a_total_that_was_read_too_early(self) -> None:
        """The rule was: the total did not move, so our write did not happen."""
        meaning = rules.total_meaning
        later = mock.patch.object(
            rules, "total_meaning", lambda t, c, now: meaning(t, c, now and replace(now, at_ms=now.at_ms + 5_000))
        )
        with later:
            self.assertIn("1 allowed, and there are", self.found(Kind(total=True)))

    def test_notices_an_accepted_job_taken_for_done(self) -> None:
        def accepted(_: Any, tool: Any, result: Any) -> rules.Ending:
            return rules.Ending(ActionState.DONE, result=rules.to_store(tool, result))

        with mock.patch.object(rules, "after_answer", accepted):
            self.assertIn("as done", self.found(Kind(job=True)))

    def test_notices_a_job_that_is_not_found_taken_for_failed(self) -> None:
        status = layer._job_status

        def not_found(*args: Any) -> Any:
            said = yield from status(*args)
            return replace(said, state=JobState.FAILED) if said.state is JobState.UNKNOWN else said

        with mock.patch.object(layer, "_job_status", not_found):
            self.assertIn("1 allowed, and there are", self.found(Kind(job=True, status_forgets=True)))

    def test_notices_a_job_that_is_taken_for_lost_too_early(self) -> None:
        """The rule was: the write is over when the call is."""
        with mock.patch.object(rules, "_after_call_ms", rules._settle_ms):
            self.assertIn("1 allowed, and there are", self.found(Kind(job=True)))

    def test_notices_the_answer_of_a_job_while_another_write_is_in_doubt(self) -> None:
        after_asking = rules.after_asking

        def first(action: ExternalAction, claim: Claim, asked: Any) -> Claim:
            slot = asked.get(claim.record.slot, claim.record)
            if slot.state is ActionState.ACCEPTED:
                return replace(claim, outcome=ClaimOutcome.REPLAY, record=slot)
            return after_asking(action, claim, asked)

        with mock.patch.object(rules, "after_asking", first):
            self.assertIn("and got an old one", self.found(Kind(job=True, allowed=2, crashes=False)))

    def test_notices_a_retry_with_an_amount_that_nobody_asked_for(self) -> None:
        class Store(MemoryActionStore):
            def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
                return super().claim(replace(action, allowed_same=action.allowed), attempt, now_ms)

        kind = Kind(allowed=2, other_amounts=True)
        self.assertIn("refunded too often", self.found(kind, store=Store))


def run_with_sqlite(seeds: range) -> list[Any]:
    """A few of the scenarios on a file, because each of its writes is flushed to the disk."""
    bad = []
    for seed in seeds:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(sqlite, "_steady_ms") as steady:

            def store(clock: Callable[[], float], path: Path = Path(folder, "actions.db")) -> Any:
                steady.side_effect = lambda: int(clock() * 1000)
                return SqliteActionStore(path)

            scenario = Scenario(seed, store=store)
            if problems := scenario.run():
                bad.append((seed, problems, scenario.world.trace))
            scenario.world.store.close()  # type: ignore[attr-defined]
    return bad


def _run(seeds: range) -> tuple[Counter[str], list[int]]:
    logging.disable(logging.CRITICAL)
    counts: Counter[str] = Counter()
    bad = []
    for seed in seeds:
        scenario = Scenario(seed)
        if scenario.run():
            bad.append(seed)
        world = scenario.world
        counts.update(calls=len(world.flows), effects=len(world.effects), crashes=world.crashes)
        counts.update(world.decisions)
    return counts, bad


def main(start: int, end: int) -> int:
    began, size = time.monotonic(), 500
    counts: Counter[str] = Counter()
    bad: list[int] = []
    parts = [range(seed, min(end, seed + size)) for seed in range(start, end, size)]
    with multiprocessing.Pool(4) as pool:
        for part, failed in pool.imap_unordered(_run, parts):
            counts += part
            bad += failed
    print(
        f"{end - start} scenarios in {time.monotonic() - began:.0f} s: {len(bad)} with problems {sorted(bad)[:20]}"
    )
    print(", ".join(f"{count} {name}" for name, count in counts.most_common()))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])) if len(sys.argv) == 3 else unittest.main())
