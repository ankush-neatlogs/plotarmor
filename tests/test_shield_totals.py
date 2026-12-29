"""IDEM-019: a system that shows only a number, such as the credit on a telephone card."""

from __future__ import annotations

import logging
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.chain import Chain
from plotarmor.interfaces import FoundTotal, Invocation, Tool, ToolTimeout, WriteRefused
from plotarmor.passport import action_receipts
from plotarmor.runtime import Armor
from plotarmor.runtime.layers import Recorder
from plotarmor.schema import (
    ActionRecord,
    ActionState,
    AgentVersion,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ContractError,
    Decision,
    ExternalAction,
    Mode,
    OtherWriters,
    Plane,
    Request,
    RunContext,
    SideEffectKind,
    ToolDef,
    Total,
    TotalMoved,
    TotalRead,
)
from plotarmor.shield import Shield, rules
from plotarmor.shield.rules import Meaning
from tests.certificate_support import events
from tests.test_shield import World

TOP_UP = ToolDef(
    name="top_up",
    version="1",
    input_schema={"type": "object", "properties": {"phone": {}, "amount": {}, "note": {}}},
    output_schema={"type": "object", "properties": {"status": {"const": "ok"}}, "required": ["status"]},
    side_effect=SideEffectKind.IRREVERSIBLE,
    timeout_ms=1_000,
    identity_fields=("phone",),
    content_fields=("amount",),
    total=Total("credit", settle_ms=200, other_writers=OtherWriters.NONE, step_field="amount"),
)
RUN, UNCERTAIN, DONE, CONFLICT = (
    Decision.RUN, Decision.REFUSE_UNCERTAIN, Decision.REFUSE_DONE, Decision.REFUSE_CONFLICT,
)  # fmt: skip


CHARGE = replace(
    TOP_UP, name="charge", total=Total("credit", settle_ms=200, other_writers=OtherWriters.NONE, step=-1, step_field="amount")
)  # fmt: skip


class Phones(World):
    """Each phone has some credit, and nothing lists what moved it. A read takes 10 milliseconds, and a
    write `takes` seconds."""

    def __init__(self) -> None:
        super().__init__()
        self.tool = TOP_UP
        self.credit: dict[str, Any] = {"P-1": 20.0, "P-2": 5.0}
        self.moves: list[tuple[str, float, float]] = []  # phone, amount, and from when on a read shows it
        self.answers: list[str] = []  # "lost": no write, no answer. "late": a write, and no answer
        self.takes, self.shown_after = 0.01, 0.0
        self.read_as_of: float | None = None  # a copy that is behind, or None
        self.reads_as: Any = None  # in place of the number

    def shows(self, phone: str = "P-1", at: float = 1e9) -> float:
        return self.credit[phone] + sum(amount for on, amount, shown in self.moves if on == phone and shown <= at)

    def move(self, phone: str, amount: float) -> dict[str, Any]:
        self.calls += 1
        self.now += self.takes
        how = self.answers.pop(0) if self.answers else "ok"
        if how != "lost":
            self.moves.append((phone, amount, self.now + self.shown_after))
        if how != "ok":
            raise ToolTimeout("no response")
        return {"status": "ok"}

    def read_total(self, identity: Any) -> FoundTotal:
        self.reads += 1
        self.now += 0.01
        if self.unreadable:
            raise OSError("no connection")
        shown = self.shows(identity["phone"], self.now if self.read_as_of is None else self.read_as_of)
        return FoundTotal(shown if self.reads_as is None else self.reads_as, of=identity["phone"])

    def invocation(self, call_id: str, arguments: dict[str, Any], task: str, execute: Any = None) -> Invocation:
        given = {"phone": "P-1", "amount": 10} | arguments
        context = RunContext(
            "org-1", "project-1", f"run-of-{call_id}", AgentVersion("agent", "1"), Plane.BUILD, self.mode,
            task_id=task, requests=self.requests,
        )  # fmt: skip
        total = self.tool.total
        sign = 1 if total is None else int(total.step)
        reads = None if total is None else self.read_total
        run = execute or (lambda: self.move(given["phone"], sign * given["amount"]))
        return Invocation(context, Tool(self.tool, run, read_total=reads), call_id, given, run)

    def slots(self, task: str = "ticket-1", phone: str = "P-1", tool: str = "top_up") -> Any:
        action = ExternalAction("org-1", "project-1", f"task:{task}", tool, {"phone": phone}, {})
        return self.store.find("org-1", "project-1", action.key)


class TotalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = Phones()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def fails(self, *args: Any, **arguments: Any) -> None:
        with self.assertRaises(ToolTimeout):
            self.world.call(*args, **arguments)

    def refused(self, decision: Decision, *args: Any, meanwhile: int = 0, **arguments: Any) -> str:
        """`meanwhile` is how many writes others make during the call."""
        calls = self.world.calls + meanwhile
        with self.assertRaises(WriteRefused) as caught:
            self.world.call(*args, **arguments)
        self.assertEqual((caught.exception.code, self.world.calls), (decision.value, calls))
        return str(caught.exception)

    def other(self, tool: ToolDef, *args: Any, **arguments: Any) -> Any:
        with mock.patch.object(self.world, "tool", tool):
            return self.world.call(*args, **arguments)

    # --- The simple case: nobody else moved it ---

    def test_a_top_up_that_happened_is_not_made_again(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        message = self.refused(DONE, "call-2")
        self.assertEqual(self.world.shows(), 30)
        self.assertIn("top_up for phone P-1 is already done: one write with amount 10.", message)
        self.assertIn("credit went from 20 to 30, which shows it.", message)
        self.assertNotIn("Nothing else was sent", message)  # a number cannot say that
        self.assertEqual(self.world.last.total, TotalMoved("credit", 20, 30, 10))
        self.assertIn("as far as credit shows: it moved by exactly this one", self.world.last.reason)
        self.assertIs(self.world.slots()[0].confirmed_by, ConfirmedBy.TOTAL)
        self.assertLess(self.world.now, 0.1)
        self.refused(DONE, "call-3")

    def test_a_top_up_that_got_lost_is_made_but_not_before_it_must_be_lost(self) -> None:
        self.world.answers = ["lost"]
        self.fails()
        self.assertEqual(self.world.call("call-2"), {"status": "ok"})
        self.assertEqual(self.world.shows(), 30)
        self.assertGreater(self.world.now, 1.2)
        self.assertEqual(self.world.last.total, TotalMoved("credit", 20, 20, 10))
        self.assertIn("as far as credit shows", self.world.last.reason)

    def test_a_top_up_that_lands_late_is_noticed(self) -> None:
        self.world.answers = ["lost"]
        self.fails()
        self.world.moves.append(("P-1", 10.0, 0.9))
        self.refused(DONE, "call-2")
        self.assertEqual(self.world.calls, 1)

    def test_any_other_change_says_nothing(self) -> None:
        for by in (5.0, 20.0, -5.0, -10.0):
            self.setUp()
            self.world.answers = ["lost"]
            self.fails()
            self.world.moves.append(("P-1", by, 0.5))
            self.world.now = 100
            message = self.refused(UNCERTAIN, "call-2")
            self.assertIn("Nobody knows yet", message)
            self.assertIn("credit cannot show it, because it moved by something else.", self.world.last.reason)

    def test_what_is_no_number_says_nothing(self) -> None:
        """Before the write, or when it is in doubt. Another reading never stands in for it."""
        for bad in ("bad", True, float("nan"), float("inf"), 10**400, [1]):
            for when in ("before", "after"):
                with self.subTest(bad=bad, when=when):
                    self.setUp()
                    self.world.answers = ["lost"]
                    self.world.reads_as = bad if when == "before" else None
                    self.fails()  # the write goes on in any case
                    self.world.now = 50
                    self.world.reads_as = None
                    self.world.call("call-2", "ticket-2", phone="P-2")
                    self.world.now = 100
                    self.world.reads_as = bad if when == "after" else None
                    self.refused(UNCERTAIN, "call-3")

    def test_the_number_of_somebody_else_says_nothing(self) -> None:
        self.world.answers = ["lost"]
        self.fails()
        self.world.now = 100
        with mock.patch.object(self.world, "read_total", lambda _: FoundTotal(20.0, of="P-9")):
            self.refused(UNCERTAIN, "call-2")

    def test_a_number_that_could_not_be_read_can_have_been_any(self) -> None:
        """So the write holds up what overlaps with it, and not what starts after it was over."""
        self.world.unreadable, self.world.answers = True, ["late", "late", "late"]
        self.fails()
        self.world.unreadable = False
        self.fails("call-2", "ticket-2", phone="P-2")
        self.refused(UNCERTAIN, "call-3", "ticket-2", phone="P-2")
        self.world.now = 100
        self.fails("call-4", "ticket-3", phone="P-2")
        self.refused(DONE, "call-5", "ticket-3", phone="P-2")

    # --- Any other write in the same time: the number does not say whose it was ---

    def test_another_write_that_began_before_ours_was_known(self) -> None:
        for how in ("ok", "late", "lost"):
            for ours in ("late", "lost"):
                with self.subTest(how=how, ours=ours):
                    self.setUp()
                    self.world.answers = [ours, how]
                    self.fails()
                    try:
                        self.world.call("call-2", "ticket-2")
                    except ToolTimeout:
                        pass
                    self.world.now = 100
                    message = self.refused(UNCERTAIN, "call-3")
                    self.assertIn("credit cannot show it, because another write moved it at the same time", message)
                    self.assertIn("because another write moved it at the same time", self.world.last.reason)
                    self.assertIn("Ask a person", message)

    def test_a_write_that_was_over_before_ours_does_not_matter(self) -> None:
        self.world.call("call-0", "ticket-2")
        self.world.now += 0.3  # settle_ms has passed, and nothing more
        self.world.answers = ["late"]
        self.fails()
        self.refused(DONE, "call-2")
        self.assertEqual(self.world.last.total, TotalMoved("credit", 30, 40, 10))

    def test_a_write_on_another_phone_does_not_matter(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        self.world.call("call-2", "ticket-2", phone="P-2")
        self.refused(DONE, "call-3")

    def test_a_write_whose_tool_shows_it_later_than_ours(self) -> None:
        """The bonus takes 5 seconds to show, and our own top-up a tenth of one."""
        slow = replace(TOP_UP, name="bonus", total=replace(TOP_UP.total, settle_ms=5_000))
        self.world.answers = ["late"]
        self.fails()
        self.world.shown_after = 5.0
        self.other(slow, "call-2", "ticket-2")
        self.world.now = 3
        self.refused(UNCERTAIN, "call-3")
        self.assertEqual(self.world.shows(), 40)

    def test_two_writes_that_cancel_each_other(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        self.world.takes = 0
        self.other(CHARGE, "call-2", "ticket-2")
        self.world.now = 3
        self.refused(UNCERTAIN, "call-3")
        self.assertEqual(self.world.calls, 2)

    def test_the_same_millisecond(self) -> None:
        """The other one is over in the millisecond in which we read the number for the first time."""
        self.world.takes, self.world.shown_after = 0, 0.2
        with mock.patch.object(self.world, "read_total", lambda _: FoundTotal(self.world.shows("P-1", self.world.now))):
            self.world.call("call-1", "ticket-2")
            self.world.now += 0.2
            self.world.answers = ["lost"]
            with self.assertRaises(ToolTimeout):
                self.other(CHARGE, "call-2")
            self.world.now = 3
            with self.assertRaises(WriteRefused) as caught:
                self.other(CHARGE, "call-3")
        self.assertEqual(caught.exception.code, UNCERTAIN.value)

    def test_a_copy_that_is_behind(self) -> None:
        """A top-up is done. A charge gets lost, and its repeat reads a copy from before the top-up."""
        self.world.call("call-1", "ticket-2")
        self.world.answers = ["lost"]
        with self.assertRaises(ToolTimeout):
            self.other(CHARGE, "call-2")
        self.world.read_as_of = 0
        with self.assertRaises(WriteRefused) as caught:
            self.other(CHARGE, "call-3")
        self.assertEqual(caught.exception.code, UNCERTAIN.value)

    def test_a_first_reading_that_takes_long(self) -> None:
        """While it is under way, another call of the same task reads, writes and gets lost, and a charge is
        made. The old number then looks as if the lost one had happened."""
        read_total = self.world.read_total

        def slow(identity: Any) -> FoundTotal:
            old = read_total(identity)
            self.world.read_total = read_total  # type: ignore[method-assign]
            self.other(CHARGE, "call-2", "ticket-2")
            self.world.answers = ["lost"]
            self.fails("call-3")
            return old

        self.world.read_total = slow  # type: ignore[method-assign]
        self.refused(UNCERTAIN, "call-1", meanwhile=2)
        self.assertEqual(self.world.shows(), 10)

    def test_a_second_reading_counts_only_if_it_began_after_the_write_had_ended(self) -> None:
        """Nobody else is there. The slow reading is older than the write that it is held against."""
        read_total = self.world.read_total

        def slow(identity: Any) -> FoundTotal:
            old = read_total(identity)
            self.world.read_total = read_total  # type: ignore[method-assign]
            self.world.answers = ["late"]
            self.fails("call-2")
            return old

        self.world.read_total = slow  # type: ignore[method-assign]
        self.refused(DONE, "call-1", meanwhile=1)
        self.assertEqual(self.world.shows(), 30)
        self.assertGreater(self.world.reads, 2)  # it was read once more

    def test_a_write_during_the_second_reading(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        self.world.now = 100
        read_total = self.world.read_total

        def slow(identity: Any) -> FoundTotal:
            self.world.read_total = read_total  # type: ignore[method-assign]
            self.other(CHARGE, "call-2", "ticket-2")
            return read_total(identity)

        self.world.read_total = slow  # type: ignore[method-assign]
        self.refused(UNCERTAIN, "call-3", meanwhile=1)

    def test_a_first_reading_that_is_behind(self) -> None:
        """The charge was over before our first reading, which still shows the number from before it. Its own
        tool says that it shows at once, and ours that a reading can be 200 milliseconds behind."""
        at_once = replace(CHARGE, total=replace(CHARGE.total, settle_ms=0))
        for pause, code in ((0.1, UNCERTAIN), (0.3, DONE)):
            self.setUp()
            self.other(at_once, "call-1", "ticket-2")
            self.world.now += pause
            self.world.read_as_of = self.world.now - 0.2
            self.world.answers = ["late"]
            self.fails("call-2")
            self.world.read_as_of = None
            self.world.now = 10
            self.refused(code, "call-3")
            self.assertEqual(self.world.calls, 2)

    def test_two_wanted_top_ups(self) -> None:
        """Never more than two. What gets lost while two are in doubt is not made, and said."""
        self.world.requests = (Request("r", "ticket", "top_up", {"phone": "P-1"}, 2),)
        for answers, made in ((["late", "late"], 40), (["lost", "late"], 30), (["late", "lost"], 30), (["lost"] * 2, 20)):
            with self.subTest(answers):
                requests = self.world.requests
                self.setUp()
                self.world.requests, self.world.answers = requests, list(answers)
                self.fails()
                self.fails("call-2")
                self.assertNotIn("had no effect", self.refused(UNCERTAIN, "call-3"))
                self.assertEqual(self.world.shows(), made)

    def test_two_wanted_top_ups_one_after_the_other(self) -> None:
        self.world.requests = (Request("r", "ticket", "top_up", {"phone": "P-1"}, 2),)
        self.world.call()
        self.world.now += 1
        self.world.answers = ["lost"]
        self.fails("call-2")
        self.world.call("call-3")
        self.assertEqual(self.world.shows(), 40)

    def test_another_amount_is_refused_with_what_the_number_shows(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        self.world.now += 0.01
        message = self.refused(CONFLICT, "call-2", amount=5)
        self.assertIn("is already done", message)
        self.assertIn("credit went from 20 to 30, which shows it.", message)
        self.assertIs(self.world.slots()[0].state, ActionState.DONE)
        self.assertEqual(self.world.last.total, TotalMoved("credit", 20, 30, 10))  # what the slot rests on
        self.refused(CONFLICT, "call-3", amount=5)
        self.assertIsNone(self.world.last.total)

    def test_a_conflict_says_nothing_about_an_earlier_write(self) -> None:
        """The first top-up got lost. What is known about the third one does not cover the time of it."""
        self.world.requests = (
            Request("r-1", "ticket", "top_up", {"phone": "P-1", "amount": 10}, 1),
            Request("r-2", "ticket", "top_up", {"phone": "P-1", "amount": 20}, 1),
        )
        self.world.answers = ["lost"]
        self.fails()
        self.world.call("call-2", "ticket-2")
        self.world.now = 10
        self.world.call("call-3", amount=20)
        self.world.now = 20
        self.refused(CONFLICT, "call-4", amount=30)
        self.assertIs(self.world.slots()[0].state, ActionState.UNCERTAIN)
        self.refused(UNCERTAIN, "call-5")

    def test_what_a_second_writer_can_cause(self) -> None:
        """docs/shield.md says this to an owner who accepts other writers. It is wrong both times."""
        self.world.answers = ["late"]
        self.fails()
        self.world.credit["P-1"] -= 10  # a call of 10 was made with this phone
        self.world.now = 100
        self.world.call("call-2")
        self.assertEqual(self.world.shows(), 30)
        self.assertEqual(self.world.calls, 2)  # topped up twice

        self.setUp()
        self.world.answers = ["lost"]
        self.fails()
        self.world.credit["P-1"] += 10  # somebody else topped it up
        self.refused(DONE, "call-2")
        self.assertEqual(self.world.calls, 1)  # never topped up, and called done

    def test_observe_mode_reads_no_number(self) -> None:
        self.world.mode, self.world.answers = Mode.OBSERVE, ["late"]
        self.fails()
        self.world.call("call-2")
        self.assertEqual((self.world.reads, self.world.shows()), (0, 40))
        self.assertEqual([d.decision for d in self.world.log.decisions], [RUN, UNCERTAIN])

    def test_a_number_that_the_owner_hides_is_not_shown(self) -> None:
        """Nor one that gives away the amount."""
        for hidden in ("credit", "amount"):
            self.setUp()
            self.world.tool = replace(TOP_UP, redact=(hidden,))
            self.world.answers = ["late"]
            self.fails(amount=17)
            message = self.refused(DONE, "call-2", amount=17)
            self.assertNotIn("37", message + self.world.last.reason)
            self.assertIsNone(self.world.last.total)

    def test_a_large_number_is_shown_in_full(self) -> None:
        self.world.credit["P-1"], self.world.answers = 1_000_000.25, ["late"]
        self.fails()
        self.assertIn("credit went from 1000000.25 to 1000010.25", self.refused(DONE, "call-2"))

    def test_a_step_is_exact_or_it_is_none(self) -> None:
        for credit, amount, moved, code in (
            (400_000_000.0, 1, 0.75, UNCERTAIN),
            (400_000_000.0, 1, 1, DONE),
            (5_000_000, 0.01, 0.01, DONE),
            (5_000_000, 0.01, 0.02, UNCERTAIN),
            (2**53 - 11, 10, 10, DONE),
            (2**53, 10, 10, UNCERTAIN),  # JSON cannot keep such a number exactly
            (0.1, 0.2, 0.2, UNCERTAIN),  # the system says 0.30000000000000004
            (Decimal("0.10"), 0.2, Decimal("0.20"), DONE),
            (Decimal("0.1"), 0.2, Decimal("0.2000000000000000000001"), UNCERTAIN),
        ):
            with self.subTest(credit=credit, moved=moved):
                self.setUp()
                self.world.credit["P-1"] = credit
                with mock.patch.object(self.world, "move", side_effect=ToolTimeout("no response")):
                    self.fails(amount=amount)
                self.world.credit["P-1"] += moved
                self.world.now = 100
                self.refused(code, "call-2", amount=amount)

    def test_the_smallest_unit_as_a_whole_number(self) -> None:
        """What docs/shield.md says to an owner whose system counts in binary fractions."""
        self.world.tool = replace(TOP_UP, total=replace(TOP_UP.total, step=100))
        cents = mock.patch.object(
            self.world, "read_total", lambda _: FoundTotal(round(self.world.shows("P-1", self.world.now) * 100))
        )
        self.world.credit["P-1"] = 0.1
        lost_answer = mock.patch.object(self.world, "move", side_effect=ToolTimeout("no response"))
        with cents, lost_answer:
            self.fails(amount=0.2)
            self.world.moves.append(("P-1", 0.2, self.world.now))
            self.refused(DONE, "call-2", amount=0.2)
        self.assertEqual(self.world.last.total, TotalMoved("credit", 10, 30, 20))

    def test_a_write_that_does_not_move_the_number(self) -> None:
        for amount in (0, "ten", True):
            self.setUp()
            with mock.patch.object(self.world, "move", side_effect=ToolTimeout("no response")):
                self.fails(amount=amount)
            self.world.now = 100
            self.refused(UNCERTAIN, "call-2", amount=amount)

    def test_refuses_a_declaration_that_makes_no_sense(self) -> None:
        total = TOP_UP.total
        assert total is not None
        cases: list[tuple[Callable[[], Any], str]] = [
            (lambda: replace(total, step=0), "step"),
            (lambda: replace(TOP_UP, total=replace(total, step_field="note")), "total.step_field"),
            (lambda: replace(TOP_UP, identity_fields=(), content_fields=()), "total"),
        ]
        for make, path in cases:
            with self.subTest(path), self.assertRaises(ContractError) as caught:
                make()
            self.assertTrue(caught.exception.path.endswith(path))
        with self.assertRaisesRegex(ValueError, "declare total and give read_total"):
            Tool(TOP_UP, print)


class TotalEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = Phones()

    def test_a_slower_reader_can_still_miss_the_write(self) -> None:
        w = self.world
        w.tool = replace(TOP_UP, total=replace(TOP_UP.total, settle_ms=0))
        w.answers = ["late"]
        with self.assertRaises(ToolTimeout):
            w.call(amount=5)
        w.now, w.read_as_of = 3, -1
        w.tool = replace(TOP_UP, total=replace(TOP_UP.total, settle_ms=5_000))
        with self.assertRaises(WriteRefused):
            w.call("repeat", amount=5)
        self.assertEqual((w.last.decision, w.calls), (UNCERTAIN, 1))
        w.now, w.read_as_of = 10, None
        with self.assertRaises(WriteRefused):
            w.call("later", amount=5)
        self.assertEqual((w.last.decision, w.calls), (DONE, 1))

    def test_the_callers_decimal_context_cannot_change_a_step_or_difference(self) -> None:
        w = self.world
        w.credit["P-1"], w.answers = 0, ["late"]
        with self.assertRaises(ToolTimeout):
            w.call(amount=0.001)
        w.now = 4
        with localcontext(prec=2, Emin=-1):
            with self.assertRaises(WriteRefused):
                w.call("repeat", amount=0.001)
            self.assertEqual((w.last.decision, w.calls), (DONE, 1))
            w.answers = ["late"]
            with self.assertRaises(ToolTimeout):
                w.call("another", "ticket-2", amount=0.001)
        self.assertEqual(w.slots("ticket-2")[0].attempt.total.step, 0.001)

    def test_the_message_distinguishes_adjacent_large_totals(self) -> None:
        w = self.world
        w.credit["P-1"], w.answers = 10**12, ["late"]
        with self.assertRaises(ToolTimeout):
            w.call(amount=1)
        with self.assertRaisesRegex(WriteRefused, "credit went from 1000000000000 to 1000000000001"):
            w.call("repeat", amount=1)

    def test_a_receipt_needs_a_valid_answer_even_if_it_names_an_effect(self) -> None:
        w = self.world
        cases = ((("ref",), "failed"), ((), "failed"), (("ref",), "ok"), ((), "ok"))
        for i, (hidden, status) in enumerate(cases):
            with self.subTest(redact=hidden, status=status):
                w.log.decisions.clear()
                w.tool = replace(TOP_UP, effect_id_field="ref", redact=hidden)
                task = f"ticket-{i}"
                answer = {"status": status, "ref": "x"}
                call = w.invocation("call-1", {}, task, lambda: answer)
                Chain(Recorder(w.log), Shield(w.store, w.log, clock=lambda: w.now)).call(call)
                [receipt] = action_receipts(events(call.context, *w.log.decisions, tools=(w.tool,)))
                expected = ActionState.DONE if status == "ok" else ActionState.UNCERTAIN
                self.assertIs(w.slots(task)[0].state, expected)
                self.assertIs(receipt.state, expected)
                self.assertIs(receipt.confirmed_by, ConfirmedBy.RESPONSE if status == "ok" else None)


class SqliteTotalEvidenceTest(TotalEvidenceTest):
    def setUp(self) -> None:
        super().setUp()
        self.world.use_sqlite(self)


class WrapperTest(unittest.TestCase):
    def test_a_total_can_be_declared_where_the_tool_is_wrapped(self) -> None:
        places = {"free": 12}
        with tempfile.TemporaryDirectory() as folder:
            armor = Armor("clerk", "1", events=Path(folder, "e.db"), actions=Path(folder, "c.db"), mode="guard", plane="build")

            @armor.tool(
                side_effect="write", identity_fields=("student", "course"), timeout_ms=1_000,
                total=Total("free", settle_ms=0, other_writers=OtherWriters.NONE, step=-1),
                read_total=lambda identity: FoundTotal(places["free"], of=identity["course"]),
            )  # fmt: skip
            def book(student: str, course: str) -> str:
                places["free"] -= 1
                raise ToolTimeout("no response")

            with armor.run(task_id="ticket-1"):
                with self.assertRaises(ToolTimeout):
                    book("S-1", "algebra")
                with self.assertRaisesRegex(WriteRefused, "already done.*free went from 12 to 11"):
                    book("S-1", "algebra")
        self.assertEqual(places, {"free": 11})


class TotalMeaningTest(unittest.TestCase):
    """The rule on its own. Our write read the number, 0, at 990, was claimed at 1,000, and is over at
    2,000. It is read again at 9,000."""

    def slot(self, work: str, state: ActionState, claimed: int, over: int, **more: Any) -> ActionRecord:
        value, key = more.get("value", 0.0), more.get("key", "k")
        total = TotalRead(key, value if key else None, 1.0, claimed - 10, more.get("settle", 200))
        attempt = Attempt("r", "c", claimed - 10, over, None, None if more.get("old") else total)
        action = ExternalAction("o", "p", work, "top_up", {"phone": "P-1"}, {})
        done = {"confirmed_by": ConfirmedBy.RESPONSE} if state is ActionState.DONE else {}
        finished = None if state is ActionState.CLAIMED else more.get("finished", over - 500)
        return ActionRecord(
            "o", "p", action.key, 1, 1, state, "top_up", action.content_sha256, attempt, finished_at_ms=finished, **done
        )  # fmt: skip

    def says(
        self, value: float | None, *others: ActionRecord, at: int = 9_000, key: str = "k", mine: ActionRecord | None = None
    ) -> Meaning:  # fmt: skip
        now = TotalRead("" if value is None else key, value, 1.0, at, 200)
        mine = mine or self.slot("mine", ActionState.UNCERTAIN, 1_000, 2_000, finished=1_400)
        return rules.total_meaning(TOP_UP, Claim(ClaimOutcome.RESOLVE, mine, at + 50, others), now).meaning

    def test_alone(self) -> None:
        self.assertEqual(self.says(1), Meaning.HAPPENED)
        self.assertEqual(self.says(1, at=1_401), Meaning.HAPPENED)  # nobody else can have moved it
        for value in (0, 1, 2):
            self.assertEqual(self.says(value, at=1_400), Meaning.TOO_EARLY)  # our call had not ended yet
        dead = self.slot("mine", ActionState.CLAIMED, 1_000, 2_000)
        self.assertEqual(self.says(1, at=2_000, mine=dead), Meaning.TOO_EARLY)
        self.assertEqual(self.says(1, at=2_001, mine=dead), Meaning.HAPPENED)
        self.assertEqual(self.says(0), Meaning.DID_NOT_HAPPEN)
        self.assertEqual(self.says(0, at=2_001), Meaning.DID_NOT_HAPPEN)
        self.assertEqual(self.says(0, at=2_000), Meaning.TOO_EARLY)
        for value in (2, -1, 0.5, None):
            self.assertEqual(self.says(value), Meaning.UNKNOWN)
            self.assertEqual(self.says(value, at=1_500), Meaning.UNKNOWN)
        self.assertEqual(self.says(1, key="other"), Meaning.UNKNOWN)

    def test_any_write_in_the_same_time_makes_it_unknown(self) -> None:
        """Also if it only touches that time with its last millisecond. A reading can be 200 behind, so the
        time begins at 790."""
        done, open_, running = ActionState.DONE, ActionState.UNCERTAIN, ActionState.CLAIMED
        for other, matters in (
            (self.slot("b", open_, 100, 789), False),
            (self.slot("b", open_, 100, 790), True),
            (self.slot("b", running, 100, 789), False),
            (self.slot("b", running, 100, 790), True),
            # For a write that has ended with an answer, that counts.
            (self.slot("b", done, 100, 4_000, finished=789), False),
            (self.slot("b", done, 100, 4_000, finished=790), True),
            (self.slot("b", done, 100, 789, finished=780), False),
            # Unless its own tool can be even further behind.
            (self.slot("b", done, 100, 4_000, finished=690, settle=300), True),
            (self.slot("b", done, 100, 4_000, finished=689, settle=300), False),
            (self.slot("b", open_, 9_050, 9_900), True),
            (self.slot("b", ActionState.FAILED, 1_500, 4_000), False),
            (self.slot("b", open_, 1_500, 4_000, key=""), True),
            # From a file or a declaration that knew no totals: nobody knows when its effect shows.
            (self.slot("b", done, 100, 790, finished=200, old=True), True),
            (self.slot("b", done, 100, 789, finished=200, old=True), False),
        ):
            with self.subTest(other):
                for value, alone in ((1, Meaning.HAPPENED), (0, Meaning.DID_NOT_HAPPEN)):
                    self.assertEqual(self.says(value, other), Meaning.UNKNOWN if matters else alone)


if __name__ == "__main__":
    unittest.main()
