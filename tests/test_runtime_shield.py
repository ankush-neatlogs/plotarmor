"""The wrapper with the real Shield and its SQLite store. The other runtime tests use a stand-in."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from plotarmor.interfaces import FoundEffect, ToolTimeout
from plotarmor.schema import Decision, ShieldDecision
from plotarmor.shield import SqliteActionStore
from tests.runtime_support import RuntimeCase


class RealShieldTest(RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.refunds: list[dict[str, Any]] = []
        self.lost = 0  # how many answers get lost after the write
        self.claims = SqliteActionStore(Path(self.path).with_name("claims.db"))
        self.addCleanup(self.claims.close)

    def refund_tool(self, mode: str) -> Any:
        armor = self.make(mode=mode, actions=self.claims, plane="build")

        def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            self.refunds.append({"id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount})
            if self.lost:
                self.lost -= 1
                raise ToolTimeout("no response")
            return self.refunds[-1]

        def read_back(identity: Any) -> list[FoundEffect]:
            return [
                FoundEffect(r["id"], {"order_id": r["order_id"], "amount": r["amount"]}, r)
                for r in self.refunds
                if r["order_id"] == identity["order_id"]
            ]

        self.armor = armor
        return armor.tool(
            create_refund,
            side_effect="irreversible",
            identity_fields=("order_id",),
            content_fields=("amount",),
            effect_id_field="id",
            timeout_ms=1000,
            read_back=read_back,
        )

    def decisions(self) -> list[tuple[Decision, bool]]:
        found = [e.body for e in self.store.events if isinstance(e.body, ShieldDecision)]
        return [(body.decision, body.enforced) for body in found]

    def test_guard_answers_a_repeat_with_the_first_refund(self) -> None:
        refund = self.refund_tool("guard")
        with self.armor.run(task_id="ticket-1"):
            first = refund("order-1", 50)
            again = refund("order-1", 50)
        self.assertEqual(len(self.refunds), 1)
        self.assertEqual(again, first)
        self.assertEqual(self.decisions(), [(Decision.RUN, True), (Decision.REPLAY, True)])

    def test_guard_finds_a_refund_whose_answer_was_lost(self) -> None:
        refund = self.refund_tool("guard")
        self.lost = 1
        with self.armor.run(task_id="ticket-1"):
            with self.assertRaises(ToolTimeout):
                refund("order-1", 50)
            again = refund("order-1", 50)
        self.assertEqual(len(self.refunds), 1)
        self.assertEqual(again, self.refunds[0])
        self.assertEqual(self.decisions(), [(Decision.RUN, True), (Decision.REPLAY, True)])

    def test_observe_decides_the_same_and_changes_nothing(self) -> None:
        refund = self.refund_tool("observe")
        with self.armor.run(task_id="ticket-1"):
            refund("order-1", 50)
            refund("order-1", 50)
        self.assertEqual(len(self.refunds), 2)
        self.assertEqual(self.decisions(), [(Decision.RUN, False), (Decision.REPLAY, False)])
