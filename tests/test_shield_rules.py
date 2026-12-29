"""The read-back table on its own: what the effects in the target system say about one attempt."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any

from plotarmor.interfaces import FoundEffect
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ExternalAction,
    Job,
    Payload,
    ToolDef,
)
from plotarmor.shield import rules
from plotarmor.shield.rules import Meaning
from tests.test_shield import REFUND

CLAIMED, UNCERTAIN, ACCEPTED, DONE, FAILED = ActionState
HAPPENED, DID_NOT, EARLY, UNKNOWN = Meaning
OVER, READ = 2_000, 5_000  # by default all attempts are over, and the read started after that
IDENTITY = {"order_id": "order-1"}


def content(amount: int) -> dict[str, Any]:
    return {"amount_minor": amount, "currency": "USD"}


def effect(name: str, amount: int = 5) -> FoundEffect:
    return FoundEffect(name, IDENTITY | content(amount), {"refund_id": name})


def slot(work: str, state: ActionState = UNCERTAIN, *, amount: int = 5, **changes: Any) -> ActionRecord:
    """`known`, `settles` and `started` go into the attempt."""
    action = ExternalAction("o", "p", work, "create_refund", IDENTITY, content(amount))
    attempt = Attempt("r", "c", changes.pop("started", 1_000), changes.pop("settles", OVER), ())
    attempt = replace(attempt, known_effect_ids=changes.pop("known", ()))
    if state is DONE:
        changes.setdefault("confirmed_by", ConfirmedBy.RESPONSE)
    finished = None if state is CLAIMED else changes.pop("finished_at_ms", 1_500)
    return ActionRecord(
        "o", "p", action.key, 1, 1, state, "create_refund", action.content_sha256, attempt,
        finished_at_ms=finished, **changes,
    )  # fmt: skip


MINE = slot("mine")


class MeaningTest(unittest.TestCase):
    def says(
        self,
        found: list[FoundEffect],
        *others: ActionRecord,
        mine: ActionRecord = MINE,
        read_at: int = READ,
        tool: ToolDef = REFUND,
    ) -> rules.Reading:
        action = ExternalAction("o", "p", "mine", "create_refund", IDENTITY, content(5))
        claim = Claim(ClaimOutcome.RESOLVE, mine, READ + 100, others)
        return rules.meaning(action, tool, claim, found, read_at)

    def check(self, meaning: Meaning, gives: str | None, *args: Any, **more: Any) -> rules.Reading:
        reading = self.says(*args, **more)
        self.assertEqual((reading.meaning, reading.effect and reading.effect.effect_id), (meaning, gives))
        return reading

    def test_alone(self) -> None:
        self.check(HAPPENED, "e1", [effect("e1")])
        self.check(HAPPENED, "e1", [effect("e1")], read_at=OVER - 1)  # it is there, so no need to wait
        self.check(DID_NOT, None, [])
        self.check(DID_NOT, None, [], read_at=OVER)
        early = self.check(EARLY, None, [], read_at=OVER - 1)
        self.assertEqual(early.settled_at_ms, OVER)
        self.check(UNKNOWN, None, [effect("partial", 4)])

    def test_effects_from_before_and_of_named_slots_are_explained(self) -> None:
        self.check(DID_NOT, None, [effect("e1")], mine=slot("mine", known=("e1",)))
        self.check(DID_NOT, None, [effect("e1")], slot("b", DONE, effect_id="e1"))
        self.check(HAPPENED, "e2", [effect("e1"), effect("e2")], slot("b", DONE, effect_id="e1"))

    def test_without_the_effects_from_before(self) -> None:
        blind = slot("mine", known=None)
        self.check(UNKNOWN, None, [effect("e1")], mine=blind)
        self.check(DID_NOT, None, [], mine=blind)
        self.check(DID_NOT, None, [effect("e1")], slot("b", DONE, effect_id="e1"), mine=blind)

    def test_one_effect_and_two_slots_that_may_have_made_it(self) -> None:
        one = [effect("e1")]
        self.check(HAPPENED, "e1", one, slot("b"))
        self.check(HAPPENED, "e1", one, slot("b", CLAIMED))
        self.check(HAPPENED, "e1", one, slot("b", FAILED), read_at=OVER - 1)
        self.check(UNKNOWN, None, one, slot("b", DONE))  # b made one, and did not say which
        # As long as one of the two can still land, it is not known who made this one.
        self.check(EARLY, None, one, slot("b", settles=READ + 1))
        self.check(EARLY, None, one, slot("b"), mine=slot("mine", settles=READ + 1))
        # With a strange effect the count does not add up: one of the two made that one.
        self.check(UNKNOWN, None, [*one, effect("partial", 4)], slot("b"))

    def test_more_effects_than_other_slots(self) -> None:
        two = [effect("e1"), effect("e2")]
        self.check(HAPPENED, "e1", two, slot("b", settles=READ + 1))
        # The answer to a running write will name its effect, so it may not be given away.
        running = self.check(EARLY, None, two, slot("b", CLAIMED, settles=READ + 1))
        self.assertEqual(running.settled_at_ms, READ + 1)

    def test_effects_that_nobody_explains(self) -> None:
        found = [effect("e1"), effect("e2"), effect("e3"), effect("partial", 4)]
        self.assertEqual(self.says(found[:2]).extra_effect_ids, ("e2",))
        self.assertEqual(self.says(found, slot("b")).extra_effect_ids, ("e3", "partial"))
        self.assertEqual(self.says(found[:2], slot("b")).extra_effect_ids, ())

    def test_a_slot_with_other_content_explains_only_such_an_effect(self) -> None:
        three = slot("b", amount=3)
        self.check(DID_NOT, None, [effect("e1", 3)], three)
        self.check(HAPPENED, "e2", [effect("e1", 3), effect("e2")], three)
        self.check(UNKNOWN, None, [effect("e1", 3), effect("e2", 3)], three)

    def test_a_tool_that_never_names_its_effects(self) -> None:
        """A slot that is still claimed can get its answer after everybody took it for lost. An answer
        without a name could then not take the effect back."""
        nameless = replace(REFUND, effect_id_field=None)
        self.check(HAPPENED, "e1", [effect("e1")], slot("b", UNCERTAIN), tool=nameless)
        self.check(UNKNOWN, None, [effect("e1")], slot("b", CLAIMED), tool=nameless)
        self.check(HAPPENED, "e1", [effect("e1"), effect("e2")], slot("b", CLAIMED), tool=nameless)

    def test_an_id_that_a_system_uses_again_explains_nothing(self) -> None:
        """b had ended, and its effect could be read, before we looked for the first time. We did not see
        it. So the one that is there now is another one with the same id."""
        mine = slot("mine", started=3_000, settles=4_000)
        settled = 3_000 - 200  # settle_ms of the tool
        self.check(UNKNOWN, None, [effect("e1")], slot("b", DONE, effect_id="e1", finished_at_ms=settled), mine=mine)
        # It ended just before we looked, so we can have missed it.
        self.check(DID_NOT, None, [effect("e1")], slot("b", DONE, effect_id="e1", finished_at_ms=settled + 1), mine=mine)

    def test_reads_again_when_another_slot_guessed_with_a_newer_read(self) -> None:
        guess = {"effect_id": "e1", "confirmed_by": ConfirmedBy.READ_BACK}
        self.check(EARLY, None, [effect("e1")], slot("b", DONE, finished_at_ms=READ, **guess))
        self.check(DID_NOT, None, [effect("e1")], slot("b", DONE, finished_at_ms=READ - 1, **guess))

    def test_what_was_over_before_our_attempt_explains_nothing_new(self) -> None:
        """Last month's equal writes, of which nobody knows what became, do not hold up this one."""
        mine = slot("mine", started=3_000, settles=4_000, known=("e0",))
        old = [slot("b", settles=2_999), slot("c", CLAIMED, settles=2_000), slot("d", DONE, settles=2_500)]
        self.check(HAPPENED, "e1", [effect("e0"), effect("e1")], *old, mine=mine)
        self.check(DID_NOT, None, [effect("e0")], *old, mine=mine)
        self.check(UNKNOWN, None, [effect("e1")], slot("d", DONE, settles=3_000), mine=mine)

    def test_an_equal_write_with_a_job(self) -> None:
        """Its job may still say that it succeeded, and need not name the effect."""
        job = AcceptedJob("job-1", Payload.of({"job_id": "job-1"}))
        tool = replace(REFUND, job=Job("job_id", 1_000))
        for state in (UNCERTAIN, ACCEPTED):
            self.check(UNKNOWN, None, [effect("e1")], slot("b", state, job=job), tool=tool)
            self.check(HAPPENED, "e1", [effect("e1"), effect("e2")], slot("b", state, job=job), tool=tool)
        self.check(HAPPENED, "e1", [effect("e1")], slot("b"), tool=tool)


class TimeTest(unittest.TestCase):
    def test_a_write_that_starts_as_late_as_possible_is_over_in_time(self) -> None:
        """Also if the process stands still for PAUSE_MS before it starts, and the tool takes all of its
        time, and the effect can be read only `settle_ms` later."""
        attempt = Attempt("r", "c", 0, rules.settles_at(REFUND, 0, rules.START_MS))
        self.assertTrue(rules.may_start(REFUND, attempt, rules.START_MS))
        self.assertFalse(rules.may_start(REFUND, attempt, rules.START_MS + 1))
        assert REFUND.timeout_ms and REFUND.read_back
        readable_at = rules.START_MS + rules.PAUSE_MS + REFUND.timeout_ms + REFUND.read_back.settle_ms
        self.assertLessEqual(readable_at, attempt.settles_at_ms)

    def test_a_job_can_be_at_work_long_after_the_call(self) -> None:
        tool = replace(REFUND, job=Job("job_id", 60_000))
        self.assertEqual(rules.settles_at(tool, 0, 0) - rules.settles_at(REFUND, 0, 0), 60_000)
        attempt, lost = Attempt("run-1", "call-1", 0, 0), rules.Ending(ActionState.UNCERTAIN)
        late, soon = (rules.settles_after_end(t, attempt, lost, 0) for t in (tool, REFUND))
        self.assertEqual(late - soon, 60_000)


if __name__ == "__main__":
    unittest.main()
