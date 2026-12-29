"""When is a value of an answer or a request the one of the call? (IDEM-023)

An answer about another thing must not settle a write, and one that only writes the same thing in another
form must not make the Shield write again. True and 1 are one value for Python and two for JSON.
"""

from __future__ import annotations

import contextlib
import itertools
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from plotarmor.interfaces import FoundEffect, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor

ANSWERED, REFUSED = "answered", "refused"
# what is different, the argument, the fields of the answer beside the id, what the repeat gets
CASES: tuple[tuple[str, Any, dict[str, Any], str], ...] = (
    ("nothing", "order-1", {"order_id": "order-1"}, ANSWERED),
    ("spaces", " order-1", {"order_id": "order-1"}, ANSWERED),
    ("a number as a fraction", 20, {"order_id": 20.0}, ANSWERED),
    ("a number as text", 20, {"order_id": "20"}, ANSWERED),
    ("a number with decimals", "20", {"order_id": "20.00"}, ANSWERED),
    ("the answer does not name it", "order-1", {}, ANSWERED),
    ("null", "order-1", {"order_id": None}, ANSWERED),
    ("another name", "order-1", {"orderId": "order-1"}, ANSWERED),
    # Nobody but the owner knows if these are the same. So nothing is said, and nothing is written.
    ("upper case", "abc", {"order_id": "ABC"}, REFUSED),
    ("a day with a time", "2026-01-05", {"order_id": "2026-01-05T00:00:00Z"}, REFUSED),
    ("a list in another order", ["a", "b"], {"order_id": ["b", "a"]}, REFUSED),
    ("another order", "order-1", {"order_id": "order-2"}, REFUSED),
)
# What the lookup of the target system does with the identity of the call.
LOOKUPS = ("finds only its own form", "finds it, in the form of the call", "finds it, in its own form", "none")


class Shop:
    """It keeps the order in its own form, which is the one in its answers."""

    def __init__(self, folder: Path, given: Any, shown: Mapping[str, Any], lookup: str) -> None:
        self.folder, self.given, self.shown, self.lookup = folder, given, shown, lookup
        self.written: list[str] = []

    def run(self) -> str:
        """The program starts, sends the call once and stops. The claims stay in their file."""
        armor = guard(self.folder / "claims.db")
        create = armor.tool(
            self.create, name="create_refund", side_effect="write", identity_fields="order_id",
            effect_id_field="refund_id", timeout_ms=10, **({} if self.lookup == "none" else {"read_back": self.find}),
        )  # fmt: skip
        try:
            with armor.run(task_id="ticket-1", read_before=False):
                create(self.given)
            return ANSWERED
        except WriteRefused:
            return REFUSED
        finally:
            close(armor)

    def create(self, order_id: Any) -> dict[str, Any]:
        self.written.append(f"refund-{len(self.written) + 1}")
        return {"refund_id": self.written[-1], **self.shown}

    def find(self, identity: Mapping[str, Any]) -> list[FoundEffect]:
        own = self.shown.get("order_id") or self.given
        if self.lookup == "finds only its own form" and identity["order_id"] != own:
            return []
        form = identity["order_id"] if self.lookup == "finds it, in the form of the call" else own
        return [FoundEffect(refund_id, {"order_id": form}) for refund_id in self.written]


class AnswerIdentityTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def test_a_write_that_was_answered_is_never_made_again(self) -> None:
        """Also after a restart, and also if the lookup does not find it."""
        for number, ((what, given, shown, repeat), lookup) in enumerate(itertools.product(CASES, LOOKUPS)):
            with self.subTest(what, lookup=lookup):
                folder = self.folder / str(number)
                folder.mkdir()
                shop = Shop(folder, given, shown, lookup)
                self.assertEqual([shop.run(), shop.run(), shop.run()], [ANSWERED, repeat, repeat])
                self.assertEqual(shop.written, ["refund-1"])

    def test_an_answer_about_another_order_does_not_use_up_a_refund_that_is_wanted(self) -> None:
        for number, (order, other) in enumerate((("order-1", "order-2"), (1, 2), (1, True), (0, False))):
            with self.subTest(order=order, answer=other):
                self.assertEqual(two_equal_refunds(self.folder / f"{number}.db", order, other), 2)

    def test_a_request_for_true_is_none_for_one(self) -> None:
        """A seat is asked for with express true, and another one with express 1. Each may be booked once."""
        for name in ("identity_fields", "content_fields"):
            for number, (first, second) in enumerate(((True, False), (True, 1), (1, True), (False, 0), ([1], [True]))):
                with self.subTest(name, first=first, second=second):
                    booked: list[Any] = []

                    def book(seat: int, express: Any, made: list[Any] = booked) -> dict[str, Any]:
                        made.append(express)
                        return {"booking_id": f"booking-{len(made)}"}

                    fields = {"identity_fields": ("seat",), "content_fields": ("express",)}
                    if name == "identity_fields":
                        fields = {name: ("seat", "express")}
                    armor = guard(self.folder / f"{name}-{number}.db")
                    tool = armor.tool(
                        book, side_effect="write", effect_id_field="booking_id", timeout_ms=10, **fields
                    )
                    asked = [{"tool": "book", "fields": {"seat": 7, "express": value}} for value in (first, second)]
                    with armor.run(task_id="ticket-1", requests=asked, read_before=False):
                        answers = [tool(7, first), tool(7, first)]
                    close(armor)
                    self.assertEqual(booked, [first])
                    self.assertEqual(answers, [{"booking_id": "booking-1"}] * 2)


def guard(claims: Path) -> Armor:
    return Armor(
        "agent", "1", events=claims.with_suffix(".events"), actions=claims, mode="guard", plane="build",
        synthetic=True, store_timeout=30.0,
    )  # fmt: skip


def close(armor: Armor) -> None:
    armor.events.close()
    armor._actions._store.close()


def two_equal_refunds(claims: Path, order: Any, other: Any) -> int:
    """Two equal refunds are wanted. The answer to the first is about the other order, the lookup shows a
    refund only after some time, and the second one gets lost. It must be made, not taken for the first."""
    refunds: list[dict[str, Any]] = []
    looked: list[bool] = []
    steps = iter(("another order", "lost", "ok"))

    def find(identity: Mapping[str, Any]) -> list[dict[str, Any]]:
        looked.append(True)
        return list(refunds) if len(looked) > 2 else []  # not yet before the first and the second call

    def create_refund(order_id: Any) -> dict[str, Any]:
        step = next(steps)
        if step == "lost":
            raise ToolTimeout("no answer")
        refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id})
        return {"refund_id": "refund-99", "order_id": other} if step == "another order" else refunds[-1]

    armor = guard(claims)
    create = armor.tool(
        create_refund, side_effect="write", identity_fields="order_id", effect_id_field="refund_id",
        timeout_ms=10, read_back=find,
    )  # fmt: skip
    asked = {"tool": "create_refund", "fields": {"order_id": order}, "count": 2}
    with armor.run(task_id="ticket-1", requests=[asked], read_before=False):
        create(order)
        with contextlib.suppress(ToolTimeout):
            create(order)
        create(order)
    close(armor)
    return len(refunds)


if __name__ == "__main__":
    unittest.main()
