"""IDEM-019: a system that shows only a number, such as the credit on a telephone card."""

from __future__ import annotations

import logging
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.interfaces import FoundTotal, Invocation, Tool, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor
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
from plotarmor.shield import rules
from plotarmor.shield.rules import Meaning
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


class Phones(World):
    """Each phone has some credit. Nothing lists the top-ups. Every call takes 10 milliseconds."""

    def __init__(self) -> None:
        super().__init__()
        self.tool = TOP_UP
        self.credit: dict[str, float] = {"P-1": 20.0, "P-2": 5.0}
        self.answers: list[str] = []  # "lost": no write, no answer. "late": a write, and no answer

    def top_up(self, phone: str, amount: float) -> dict[str, Any]:
        self.calls += 1
        self.now += 0.01
        how = self.answers.pop(0) if self.answers else "ok"
        if how != "lost":
            self.credit[phone] += amount
        if how != "ok":
            raise ToolTimeout("no response")
        return {"status": "ok"}

    def read_total(self, identity: Any) -> FoundTotal:
        self.reads += 1
        self.now += 0.01
        if self.unreadable:
            raise OSError("no connection")
        return FoundTotal(self.credit[identity["phone"]], of=identity["phone"])

    def invocation(self, call_id: str, arguments: dict[str, Any], task: str, execute: Any = None) -> Invocation:
        given = {"phone": "P-1", "amount": 10} | arguments
        context = RunContext(
            "org-1", "project-1", f"run-of-{call_id}", AgentVersion("agent", "1"), Plane.BUILD, self.mode,
            task_id=task, requests=self.requests,
        )  # fmt: skip
        tool = Tool(self.tool, self.top_up, read_total=self.read_total)
        run = execute or (lambda: self.top_up(given["phone"], given["amount"]))
        return Invocation(context, tool, call_id, given, run)

    def slots(self, task: str = "ticket-1", phone: str = "P-1") -> Any:
        action = ExternalAction("org-1", "project-1", f"task:{task}", "top_up", {"phone": phone}, {})
        return self.store.find("org-1", "project-1", action.key)


class TotalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = Phones()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def fails(self, *args: Any, **arguments: Any) -> None:
        with self.assertRaises(ToolTimeout):
            self.world.call(*args, **arguments)

    def refused(self, decision: Decision, *args: Any, **arguments: Any) -> str:
        calls = self.world.calls
        with self.assertRaises(WriteRefused) as caught:
            self.world.call(*args, **arguments)
        self.assertEqual((caught.exception.code, self.world.calls), (decision.value, calls))
        return str(caught.exception)

    def test_a_top_up_that_happened_is_not_made_again(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        message = self.refused(DONE, "call-2")
        self.assertEqual(self.world.credit["P-1"], 30)
        self.assertIn("top_up for phone P-1 is already done: one write with amount 10.", message)
        self.assertIn("credit went from 20 to 30, which shows it.", message)
        self.assertNotIn("Nothing else was sent", message)  # a number cannot say that
        self.assertEqual(self.world.last.total, TotalMoved("credit", 20, 30, 10, 0))
        self.assertIs(self.world.slots()[0].confirmed_by, ConfirmedBy.TOTAL)
        self.assertLess(self.world.now, 0.1)
        self.refused(DONE, "call-3")

    def test_a_top_up_that_got_lost_is_made_but_not_before_it_must_be_lost(self) -> None:
        self.world.answers = ["lost"]
        self.fails()
        self.assertEqual(self.world.call("call-2"), {"status": "ok"})
        self.assertEqual(self.world.credit["P-1"], 30)
        self.assertGreater(self.world.now, 1.2)
        self.assertEqual(self.world.last.total, TotalMoved("credit", 20, 20, 10, 0))
        self.assertIn("as far as credit shows", self.world.last.reason)

    def test_a_top_up_that_lands_late_is_noticed(self) -> None:
        self.world.answers = ["lost"]
        self.fails()
        self.world.later.append((0.9, lambda: self.world.credit.update({"P-1": 30.0})))
        self.refused(DONE, "call-2")
        self.assertEqual(self.world.calls, 1)

    def test_any_other_change_says_nothing(self) -> None:
        for after in (25.0, 40.0, 15.0):
            self.setUp()
            self.world.answers = ["lost"]
            self.fails()
            self.world.credit["P-1"] = after
            self.world.now = 100
            self.assertIn("Nobody knows yet", self.refused(UNCERTAIN, "call-2"))

    def test_without_the_number_from_before_nothing_can_be_compared(self) -> None:
        self.world.unreadable, self.world.answers = True, ["late"]
        self.fails()  # the write goes on although the number could not be read
        self.world.unreadable = False
        self.world.now = 100
        self.refused(UNCERTAIN, "call-2")
        # From now on this write can have moved any number, and nobody knows which. So a later one that
        # starts after it was over is not held up by it, and one that overlapped with it is.
        self.world.answers = ["late"]
        self.fails("call-3", "ticket-2", phone="P-2")
        self.refused(DONE, "call-4", "ticket-2", phone="P-2")

    def test_other_writes_on_the_same_number_are_taken_into_account(self) -> None:
        """Two tickets, one phone. Ours got lost, and the other one happened: the number moved by 10."""
        self.world.answers = ["lost"]
        self.fails()
        self.world.call("call-2", "ticket-2")
        self.assertEqual(self.world.call("call-3"), {"status": "ok"})
        self.assertEqual(self.world.last.total, TotalMoved("credit", 20, 30, 10, 10))
        self.assertEqual(self.world.credit["P-1"], 40)

    def test_another_ticket_that_is_in_doubt_too(self) -> None:
        """Both are in doubt. The second one read the number before it wrote, which tells about the first."""
        self.world.answers = ["late", "lost"]
        self.fails()
        self.fails("call-2", "ticket-2")
        self.refused(DONE, "call-3")
        self.assertEqual(self.world.call("call-4", "ticket-2"), {"status": "ok"})
        self.assertEqual(self.world.credit["P-1"], 40)

    def test_two_wanted_top_ups(self) -> None:
        self.world.requests = (Request("r", "ticket", "top_up", {"phone": "P-1"}, 2),)
        for answers in (["late", "late"], ["lost", "late"], ["late", "lost"], ["lost", "lost"]):
            with self.subTest(answers):
                requests = self.world.requests
                self.setUp()
                self.world.requests, self.world.answers = requests, list(answers)
                self.fails()
                self.fails("call-2")
                for call_id in ("call-3", "call-4", "call-5"):
                    try:
                        self.world.call(call_id)
                    except WriteRefused as refused:
                        self.assertEqual(refused.code, DONE.value)
                self.assertEqual(self.world.credit["P-1"], 40)

    def test_another_amount_is_refused_with_what_the_number_shows(self) -> None:
        self.world.answers = ["late"]
        self.fails()
        message = self.refused(CONFLICT, "call-2", amount=5)
        self.assertIn("is already done", message)
        self.assertIs(self.world.slots()[0].state, ActionState.DONE)

    def test_what_a_second_writer_can_cause(self) -> None:
        """docs/shield.md says this to an owner who accepts other writers. It is wrong both times."""
        self.world.answers = ["late"]
        self.fails()
        self.world.credit["P-1"] -= 10  # a call of 10 was made with this phone
        self.world.now = 100
        self.world.call("call-2")
        self.assertEqual(self.world.credit["P-1"], 30)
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
        self.assertEqual((self.world.reads, self.world.credit["P-1"]), (0, 40))
        self.assertEqual([d.decision for d in self.world.log.decisions], [RUN, UNCERTAIN])

    def test_a_number_that_the_owner_hides_is_not_recorded(self) -> None:
        self.world.tool = replace(TOP_UP, redact=("credit",))
        self.world.answers = ["late"]
        self.fails()
        message = self.refused(DONE, "call-2")
        self.assertNotIn("20", message)
        self.assertIsNone(self.world.last.total)

    def test_money_in_binary_fractions(self) -> None:
        self.world.credit["P-1"], self.world.answers = 0.1, ["late"]
        self.fails(amount=0.2)
        self.assertNotEqual(self.world.credit["P-1"], 0.3)  # 0.30000000000000004
        self.refused(DONE, "call-2", amount=0.2)

    def test_a_write_that_does_not_move_the_number(self) -> None:
        for amount in (0, "ten"):
            self.setUp()
            with mock.patch.object(self.world, "top_up", side_effect=ToolTimeout("no response")):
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
    """The rule on its own. Our write was claimed at 1,000 and is over at 2,000. The number was 0."""

    def slot(self, work: str, state: ActionState, claimed: int, over: int, **more: Any) -> ActionRecord:
        step, value, key = more.get("step", 1.0), more.get("value", 0.0), more.get("key", "k")
        total = TotalRead(key, value if key else None, step, claimed - 10, claimed)
        attempt = Attempt("r", "c", claimed - 10, over, None, total)
        action = ExternalAction("o", "p", work, "top_up", {"phone": "P-1"}, {})
        done = {"confirmed_by": ConfirmedBy.RESPONSE} if state is ActionState.DONE else {}
        finished = None if state is ActionState.CLAIMED else more.get("finished", over - 500)
        return ActionRecord(
            "o", "p", action.key, 1, 1, state, "top_up", action.content_sha256, attempt, finished_at_ms=finished, **done
        )  # fmt: skip

    def says(self, value: float | None, *others: ActionRecord, at: int = 9_000, mine: Any = None) -> Meaning:
        mine = mine or self.slot("mine", ActionState.UNCERTAIN, 1_000, 2_000)
        now = TotalRead("k" if value is not None else "", value, 1.0, at)
        claim = Claim(ClaimOutcome.RESOLVE, mine, at + 50, others)
        return rules.total_meaning(TOP_UP, claim, now).meaning

    def test_alone(self) -> None:
        self.assertEqual(self.says(1), Meaning.HAPPENED)
        self.assertEqual(self.says(1, at=1_500), Meaning.HAPPENED)
        self.assertEqual(self.says(0), Meaning.DID_NOT_HAPPEN)
        self.assertEqual(self.says(0, at=1_999), Meaning.TOO_EARLY)
        self.assertEqual(self.says(2), Meaning.UNKNOWN)
        self.assertEqual(self.says(None), Meaning.UNKNOWN)

    def test_other_writes(self) -> None:
        done, open_, failed = ActionState.DONE, ActionState.UNCERTAIN, ActionState.FAILED
        later = self.slot("b", done, 3_000, 4_000)
        self.assertEqual(self.says(1, later), Meaning.DID_NOT_HAPPEN)
        # Its first reading was made when ours was over, and did not show it. Now the number says it does.
        self.assertEqual(self.says(2, later), Meaning.UNKNOWN)
        self.assertEqual(self.says(0, later), Meaning.UNKNOWN)  # it must show the step of the other one
        self.assertEqual(self.says(2, self.slot("b", done, 1_500, 4_000)), Meaning.HAPPENED)
        # Its first reading already had our step in it.
        self.assertEqual(self.says(1, self.slot("b", open_, 3_000, 4_000, value=1.0)), Meaning.HAPPENED)
        # It began before ours. Its own first reading tells on which side of ours it landed.
        self.assertEqual(self.says(1, self.slot("b", done, 500, 4_000, finished=1_200)), Meaning.DID_NOT_HAPPEN)
        earlier = self.slot("b", done, 500, 4_000, finished=1_200, value=-1.0)
        self.assertEqual(self.says(1, earlier), Meaning.HAPPENED)
        # If it read the number at the same time as we did, nobody knows.
        self.assertEqual(self.says(1, self.slot("b", done, 995, 4_000, finished=1_200)), Meaning.UNKNOWN)
        self.assertEqual(self.says(1, self.slot("b", failed, 500, 4_000)), Meaning.HAPPENED)
        self.assertEqual(self.says(1, self.slot("b", open_, 500, 4_000, step=7.0)), Meaning.HAPPENED)
        # Still under way: wait, unless the number is clear all the same.
        running = self.slot("b", ActionState.CLAIMED, 1_500, 9_500, step=1.0)
        self.assertEqual(self.says(1, running), Meaning.TOO_EARLY)
        self.assertEqual(self.says(2, running), Meaning.HAPPENED)
        # A write whose number could not be read can have moved this one.
        self.assertEqual(self.says(1, self.slot("b", done, 3_000, 4_000, key="")), Meaning.UNKNOWN)
        self.assertEqual(self.says(1, self.slot("b", done, 200, 900, key="", finished=400)), Meaning.HAPPENED)

    def test_too_many_ways_are_no_answer(self) -> None:
        many = [self.slot(f"b{i}", ActionState.UNCERTAIN, 500, 4_000, step=0.1 * 2**i) for i in range(20)]
        self.assertEqual(self.says(1, *many), Meaning.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
