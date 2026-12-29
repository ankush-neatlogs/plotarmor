"""A write whose answer is about another thing, or may be: only an effect or a person settles it (IDEM-023).

tests/test_answer_identity.py has the cases seen from the agent. Here are the values that cannot be
compared, how such a write ends, and what it means for the other writes to the same thing.
"""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import UUID

from plotarmor.interfaces import ToolError, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import ActionRecord, ActionState, ConfirmedBy, Decision, Request
from plotarmor.schema.action import NEVER_MS, clearly_same, normal
from plotarmor.shield import CannotSettle, SqliteActionStore, rules, settle, sqlite
from tests.test_shield import World

LARGE = 9007199254740993123
SAYS: dict[str, Any] = {"person": "Ana", "reason": "I looked in the dashboard"}


class ValueTest(unittest.TestCase):
    def test_a_plain_decimal_is_the_same_number(self) -> None:
        for shown, asked in (
            (20, "20"), (20.0, "20"), ("20", 20), ("20.00", "20"), ("20.00", 20), (" 20 ", 20), (-5, "-5.0"), (0.5, "0.50"),
            (str(LARGE), str(LARGE)), ("order-1 ", "order-1"), ("e\u0301", "\u00e9"), ({"a": 1.0}, {"a": 1}),
        ):  # fmt: skip
            with self.subTest(shown=shown, asked=asked):
                self.assertTrue(clearly_same(shown, normal(asked)))

    def test_what_only_looks_like_the_number_is_not_clear(self) -> None:
        texts = (("007", "7"), ("12E3", "12000"), ("1e3", "1000"), ("1_000", "1000"), ("1,000", "1000"), ("+49", "49"),
                 ("5.", "5"), (".5", "0.5"), ("--5", "5"), ("0x10", "16"), ("\u0662", "2"), ("20\n1", "201"))  # fmt: skip
        for shown, asked in (
            *texts, ("007", 7), ("12E3", 12_000), ("1e3", 1000), ("NaN", "nan"), ("Infinity", "inf"),
            (True, 1), (1, True), (True, "1"), ("true", True), ([20], ["20"]), ([1], [True]), (LARGE - 1, str(LARGE)),
        ):  # fmt: skip
            with self.subTest(shown=shown, asked=asked):
                self.assertFalse(clearly_same(shown, normal(asked)))

    def test_what_has_no_json_form_is_not_clear(self) -> None:
        endless: list[Any] = []
        endless.append(endless)
        for shown in (LARGE, UUID(int=7), Decimal(20), float("nan"), object(), b"20", {1: 2}, "\ud800", endless):
            with self.subTest(type(shown).__name__):
                self.assertFalse(clearly_same(shown, "20"))


class AnswerTest(unittest.TestCase):
    def test_the_agent_gets_the_answer_of_the_tool_also_if_nobody_can_compare_it(self) -> None:
        """Its large id, UUID or Decimal is no error of the agent, and the write is not made again."""
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

        class Strange(dict):  # type: ignore[type-arg]
            def get(self, *_: Any) -> Any:
                raise RuntimeError("it fails when it is read")

        endless: list[Any] = []
        endless.append(endless)
        answers: list[Any] = [
            {"order_id": value, "refund_id": "refund-1"}
            for value in (LARGE, UUID(int=7), Decimal(20), float("nan"), object(), endless)
        ]
        for number, answer in enumerate([*answers, Strange(order_id="20")]):
            for lookup in (None, lambda _: []):
                with self.subTest(number=number, lookup=lookup), tempfile.TemporaryDirectory() as folder:
                    made = []

                    def create_refund(order_id: str, given: Any = answer, made: list[str] = made) -> Any:
                        made.append(order_id)
                        return given

                    more: dict[str, Any] = {} if lookup is None else {"read_back": lookup}
                    armor = Armor("agent", "1", events=Path(folder) / "e.db", actions=Path(folder) / "c.db", mode="guard")
                    tool = armor.tool(
                        create_refund, side_effect="write", identity_fields="order_id", effect_id_field="refund_id",
                        timeout_ms=10, **more,
                    )  # fmt: skip
                    with armor.run(task_id="ticket-1"):
                        self.assertIs(tool("20"), answer)
                        for _ in range(2):
                            with self.assertRaises(WriteRefused):
                                tool("20")
                    self.assertEqual(made, ["20"])
                    armor.events.close()  # type: ignore[attr-defined]
                    armor._actions._store.close()  # type: ignore[union-attr]


class EndTest(unittest.TestCase):
    """With the store in a file, which stays when the program ends, and with a clock of our own."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "claims.db")
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.world = World()
        patched = mock.patch.object(sqlite, "_steady_ms", lambda: int(self.world.now * 1000))
        patched.start()
        self.addCleanup(patched.stop)
        self.open()
        self.hidden = False  # whether the lookup of the system shows nothing
        shown = self.world.read_back
        self.world.read_back = lambda identity: [] if self.hidden else shown(identity)  # type: ignore[method-assign]

    def open(self) -> None:
        self.world.store = store = SqliteActionStore(self.path)
        self.addCleanup(store.close)

    def other_order(self, refund: dict[str, Any]) -> dict[str, Any]:
        return {**refund, "refund_id": "refund-99", "order_id": "order-2"}

    def answers(self, behavior: Callable[[dict[str, Any]], Any], call_id: str = "call-1", **changes: Any) -> Any:
        with mock.patch.object(self.world, "behavior", behavior):
            return self.world.call(call_id, **changes)

    def lost(self, call_id: str, **changes: Any) -> None:
        """The call never reached the system, and nobody knows."""
        with mock.patch.object(self.world, "execute", side_effect=ToolTimeout("no response")):
            with self.assertRaises(ToolTimeout):
                self.world.call(call_id, **changes)

    def refused(self, call_id: str, **changes: Any) -> WriteRefused:
        with self.assertRaises(WriteRefused) as caught:
            self.world.call(call_id, **changes)
        return caught.exception

    def slot(self) -> ActionRecord:
        """As it is in the file, and as another program would read it."""
        slot = self.world.slots()[0]
        self.assertEqual(ActionRecord.from_dict(json.loads(json.dumps(slot.to_dict()))), slot)
        return slot

    def test_an_empty_lookup_never_means_that_it_did_not_happen(self) -> None:
        self.hidden = True
        self.assertEqual(self.answers(self.other_order)["order_id"], "order-2")
        for i in range(3):
            self.world.now += 10_000_000
            self.world.store.close()
            self.open()
            self.assertEqual(self.refused(f"again-{i}").code, Decision.REFUSE_UNCERTAIN)
        self.assertEqual(self.world.calls, 1)
        self.assertIn("answered about something else", self.world.log.decisions[-1].reason)

    def test_a_found_effect_settles_it(self) -> None:
        self.answers(self.other_order)
        self.assertEqual(self.world.call("call-2")["refund_id"], "refund-1")
        slot = self.slot()
        self.assertEqual((slot.state, slot.effect_id, slot.confirmed_by), (ActionState.DONE, "refund-1", ConfirmedBy.READ_BACK))
        self.assertEqual(self.world.calls, 1)

    def test_it_stays_so_if_another_write_turns_out_to_have_the_effect(self) -> None:
        self.answers(self.other_order)
        self.world.call("call-2")
        guessed = self.slot()
        other = replace(guessed, slot=2, confirmed_by=ConfirmedBy.RESPONSE)
        _, back = rules.give_effect(other, [guessed])
        self.assertIs(back.state, ActionState.UNCERTAIN)
        self.assertTrue(back.attempt.never_settles)

    def settle(self, happened: bool, **more: Any) -> ActionRecord:
        slot = self.world.slots()[0]
        return settle(self.world.store, slot.org_id, slot.project_id, slot.action_key, 1, happened=happened, **SAYS, **more)

    def test_a_person_settles_it_and_then_it_is_a_write_like_any_other(self) -> None:
        self.hidden = True
        self.answers(self.other_order)
        self.assertTrue(self.slot().attempt.never_settles)
        with self.assertRaisesRegex(CannotSettle, r"Look again in \d seconds"):
            self.settle(False)
        self.assertEqual(self.world.store.in_doubt(), [])
        self.world.now += 10
        self.assertEqual(len(self.world.store.in_doubt()), 1)
        self.settle(False)
        self.assertFalse(self.slot().attempt.never_settles)

        def declined(_: Any) -> Any:
            self.world.ledger.pop()
            raise ToolError("card_expired", "no")

        with self.assertRaises(ToolError):
            self.answers(declined, "call-2")
        self.assertEqual((self.slot().state, self.slot().attempt.never_settles), (ActionState.FAILED, False))
        self.lost("call-3")
        self.assertFalse(self.slot().attempt.never_settles)
        self.assertEqual(self.world.call("call-4")["order_id"], "order-1")  # an empty lookup counts again
        self.assertEqual([said.person for said in self.slot().settlements], ["Ana"])

    def test_a_person_says_that_it_happened(self) -> None:
        self.hidden = True
        self.answers(self.other_order)
        self.world.now += 10
        self.settle(True, effect_id="refund-1")
        self.assertEqual((self.slot().state, self.slot().attempt.never_settles), (ActionState.DONE, False))
        self.assertEqual(self.refused("call-2").code, Decision.REFUSE_DONE)

    def test_two_are_wanted_and_the_other_one_was_lost(self) -> None:
        for lost_first in (False, True):
            with self.subTest(lost_first=lost_first):
                self.setUp()
                self.world.requests = (Request("r-1", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
                self.hidden = True
                if lost_first:
                    self.lost("call-1")
                self.answers(self.other_order, "call-2")
                if not lost_first:
                    self.lost("call-3")
                self.hidden = False
                self.world.call("call-4")
                self.assertEqual(len(self.world.ledger), 2)

    def test_the_effect_is_not_given_to_the_lost_write_of_another_ticket(self) -> None:
        """Ticket 1 made the refund that is there. Ticket 2 must not be told that it is its own."""
        self.hidden = True
        self.answers(self.other_order, "call-1", task="ticket-1")
        self.lost("call-2", task="ticket-2")
        self.hidden = False
        self.world.now += 10
        self.assertEqual(self.refused("call-3", task="ticket-2").code, Decision.REFUSE_UNCERTAIN)
        self.assertEqual(self.world.call("call-4", task="ticket-1")["refund_id"], "refund-1")
        self.assertEqual(self.world.call("call-5", task="ticket-2")["refund_id"], "refund-2")
        self.assertEqual(len(self.world.ledger), 2)

    def test_a_refusal_for_other_content_does_not_promise_another_look(self) -> None:
        self.hidden = True
        self.answers(self.other_order)
        text = str(self.refused("call-2", amount_minor=4_000))
        self.assertNotIn("Call it again", text)
        self.assertIn("plotarmor settle", text)

    def test_the_time_that_never_comes_can_be_stored(self) -> None:
        self.answers(self.other_order)
        attempt = self.slot().attempt
        self.assertTrue(NEVER_MS <= attempt.settles_at_ms < 2**53)
        self.assertLess(attempt.over_at_ms - attempt.at_ms, 60_000)


if __name__ == "__main__":
    unittest.main()
