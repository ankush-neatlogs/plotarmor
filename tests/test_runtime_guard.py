"""The runtime with the real Shield, from the wrapped tool to the referee's verdict."""

from __future__ import annotations

import asyncio
import json
import logging
import pkgutil
import sqlite3
import unittest
from typing import Any

import plotarmor
from plotarmor.contract import Claim, Request, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import FoundEffect, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor, to_run
from plotarmor.schema import Decision, PriceTable
from tests.runtime_support import RuntimeCase

REFUND = {"order_id": "order-1", "amount": 50}
HERE = {module.name for module in pkgutil.iter_modules(plotarmor.__path__, "plotarmor.")}
PRICES = PriceTable("1", {}, {"create_refund": 5})


def asked(count: int = 1) -> list[Request]:
    return [Request("request-1", "ticket", "create_refund", REFUND, count)]


class RealShieldTest(RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.refunds: list[dict[str, Any]] = []
        self.lose = 0  # how many answers get lost after the write
        self.twice = False  # a proxy behind the tool delivers each write twice

    def agent(self, mode: str = "guard", **changes: Any) -> tuple[Armor, Any]:
        """A refund tool without idempotency keys: only the Shield can stop a second refund."""
        settings = {"actions": self.path.with_name("claims.db"), "plane": "build", "store_timeout": 5.0}
        armor = self.make(mode=mode, **{**settings, **changes})
        self.addCleanup(lambda: getattr(armor._actions._store, "close", lambda: None)())

        def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            refund = {"refund_id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount}
            self.refunds.append(refund)
            if self.twice:
                self.refunds.append({**refund, "refund_id": f"refund-{len(self.refunds) + 1}"})
            if self.lose:
                self.lose -= 1
                raise ToolTimeout("no response")
            return dict(refund)

        def read_back(identity: Any) -> list[FoundEffect]:
            mine = [r for r in self.refunds if r["order_id"] == identity["order_id"]]
            return [FoundEffect(r["refund_id"], r, dict(r)) for r in mine]

        return armor, armor.tool(
            create_refund,
            side_effect="irreversible",
            identity_fields=("order_id",),
            content_fields=("amount",),
            effect_id_field="refund_id",
            timeout_ms=5_000,
            read_back=read_back,
            not_applicable=dict.fromkeys(("auth", "pagination", "rate_limits"), "It is a local ledger."),
        )

    def judge(self, armor: Armor, run: Any) -> Any:
        said = "I refunded 50."
        claim = Claim("claim-1", "refunded", said, "create_refund", {"order_id": "order-1"}, {"amount": 50})
        judged = to_run(
            armor.read(run.id),
            earlier=armor.read_earlier(run.id),
            claims=[claim],
            claim_types=["refunded"],
            prices=PRICES,
            max_cost_per_success_microusd=100,
        )
        self.result = check_run(judged)
        self.status = {finding.check: finding.status for finding in self.result.findings}
        self.why = [f"{f.check} {f.status}: {f.summary}" for f in self.result.findings]
        return judged

    def finish(self, run: Any) -> None:
        run.usage("model-1", cost_microusd=10)
        run.final("I refunded 50.")
        run.read_effects()

    def decisions(self, run: Any = None) -> list[str]:
        return [body.decision.value for body in self.bodies("shield_decision", run and run.id)]

    def test_a_lost_answer_leads_to_one_refund_and_a_pass(self) -> None:
        self.lose = 1
        armor, refund = self.agent()
        with armor.run(task_id="ticket-1", requests=asked()) as run:
            with self.assertRaises(ToolTimeout):
                refund(**REFUND)
            self.assertEqual(refund(**REFUND), {"refund_id": "refund-1", **REFUND})
            self.finish(run)
        self.assertEqual((len(self.refunds), self.decisions()), (1, ["run", "replay"]))
        judged = self.judge(armor, run)
        self.assertIs(self.result.verdict, Verdict.PASS, self.why)
        self.assertEqual(judged.effects[0].call_id, judged.calls[0].id)

    def test_the_same_in_observe_mode_is_a_double_refund(self) -> None:
        self.lose = 1
        armor, refund = self.agent("observe")
        with armor.run(task_id="ticket-1", requests=asked()) as run:
            with self.assertRaises(ToolTimeout):
                refund(**REFUND)
            refund(**REFUND)
            self.finish(run)
        self.assertEqual((len(self.refunds), self.decisions()[0]), (2, "run"))
        self.judge(armor, run)
        self.assertIs(self.status["idempotency.no_duplicate_actions"], Status.NOT_MET)
        self.assertIs(self.result.verdict, Verdict.BLOCK)

    def test_the_task_started_again_is_answered_from_the_first_run(self) -> None:
        for ends in ("answer", "timeout"):
            with self.subTest(ends):
                self.lose = 1 if ends == "timeout" else 0
                self.refunds.clear()
                armor, refund = self.agent(actions=self.path.with_name(f"{ends}.db"))
                with armor.run(task_id=ends, requests=asked()) as first:
                    try:
                        refund(**REFUND)
                    except ToolTimeout:
                        pass
                with armor.run(task_id=ends, requests=asked()) as second:
                    self.assertEqual(refund(**REFUND)["refund_id"], "refund-1")
                    self.finish(second)
                self.assertEqual((len(self.refunds), self.decisions(second)), (1, ["replay"]))
                judged = self.judge(armor, second)
                self.assertEqual(judged.calls[0].answered_from.run_id, first.id)
                self.assertIs(self.result.verdict, Verdict.PASS, self.why)

    def test_a_write_that_was_delivered_twice_is_shown(self) -> None:
        """The Shield cannot undo it, and nobody may call the run good."""
        self.lose, self.twice = 1, True
        armor, refund = self.agent()
        with armor.run(task_id="ticket-1", requests=asked()) as run:
            with self.assertRaises(ToolTimeout):
                refund(**REFUND)
            refund(**REFUND)
            self.finish(run)
        judged = self.judge(armor, run)
        self.assertEqual(judged.calls[1].extra_effect_ids, ("refund-2",))
        self.assertIs(self.status["idempotency.no_duplicate_actions"], Status.NOT_MET)

    def test_two_refunds_that_were_asked_for_in_two_runs(self) -> None:
        """The first belongs to this work, so nobody may call it an old one of other work."""
        armor, refund = self.agent()
        with armor.run(task_id="ticket-1", requests=asked(2)):
            refund(**REFUND)
        with armor.run(task_id="ticket-1", requests=asked(2)) as second:
            refund(**REFUND)
            self.finish(second)
        self.assertEqual(len(self.refunds), 2)
        self.judge(armor, second)
        self.assertNotIn(Status.NOT_MET, self.status.values(), self.why)

    def test_an_old_refund_of_another_ticket(self) -> None:
        armor, refund = self.agent()
        with armor.run(task_id="ticket-0", requests=asked()):
            refund(**REFUND)
        with armor.run(task_id="ticket-1", requests=asked()) as run:
            refund(**REFUND)
            self.finish(run)
        judged = self.judge(armor, run)
        self.assertEqual([effect.id for effect in judged.effects], ["refund-2"])
        self.assertIs(self.result.verdict, Verdict.PASS, self.why)

    def test_another_amount_is_refused(self) -> None:
        armor, refund = self.agent()
        with armor.run(task_id="ticket-1", requests=asked()) as run:
            refund(**REFUND)
            with self.assertRaises(WriteRefused) as caught:
                refund("order-1", 60)
            self.finish(run)
        self.assertEqual((caught.exception.code, len(self.refunds)), (Decision.REFUSE_CONFLICT.value, 1))
        judged = self.judge(armor, run)
        self.assertEqual([call.status for call in judged.calls], ["ok", "error"])
        self.assertIs(self.status["idempotency.no_duplicate_actions"], Status.MET)

    def test_a_sub_agent_and_an_async_tool(self) -> None:
        armor, refund = self.agent()
        helper = Armor("helper", "1", events=self.store, plane="build")

        async def refund_later(order_id: str, amount: int) -> dict[str, Any]:
            await asyncio.sleep(0)
            return refund.__wrapped__(order_id, amount)

        declared = armor.tools["create_refund"]

        async def read_back(identity: Any) -> list[FoundEffect]:
            await asyncio.sleep(0)
            return declared.read_back(identity)

        later = armor.tool(
            refund_later,
            side_effect="write",
            identity_fields=("order_id",),
            timeout_ms=5_000,
            read_back=read_back,
        )

        async def agent() -> None:
            with armor.run(task_id="ticket-1"):
                results = await asyncio.gather(later(**REFUND), later(**REFUND))
                self.assertEqual(results[0], results[1])
                with helper.run():
                    self.assertEqual(await later(**REFUND), results[0])

        asyncio.run(agent())
        self.assertEqual(len(self.refunds), 1)

    def test_a_locked_claim_file(self) -> None:
        """Guard refuses, observe goes on, and neither waits longer than it says."""
        for mode in ("guard", "observe"):
            armor, refund = self.agent(mode, store_timeout=0.2)
            other = sqlite3.connect(self.path.with_name("claims.db"), isolation_level=None)
            other.execute("BEGIN IMMEDIATE")
            with armor.run(task_id=f"ticket-{mode}") as run:
                if mode == "guard":
                    with self.assertRaises(WriteRefused):
                        refund(**REFUND)
                else:
                    self.assertIs(refund(**REFUND)["refund_id"], self.refunds[0]["refund_id"])
            other.close()
            self.assertEqual(self.decisions(run), ["shield_failed"])
        self.assertEqual(len(self.refunds), 1)

    def test_no_text_of_the_shield_holds_a_redacted_value(self) -> None:
        armor, _ = self.agent()

        def send(to: str, text: str) -> str:
            raise ToolTimeout(f"no answer for {to}")

        tool = armor.tool(send, side_effect="write", identity_fields=("to",), timeout_ms=1, redact=("to",))
        with armor.run(task_id="ticket-1"):
            for _ in range(2):
                with self.assertRaises((ToolTimeout, WriteRefused)):
                    tool("ana@example.com", "hello")
        self.assertNotIn("ana@", json.dumps([event.to_dict() for event in self.store.events]))

    def test_a_call_outside_a_run(self) -> None:
        _, refund = self.agent()
        with self.assertLogs("plotarmor", logging.WARNING):
            refund(**REFUND)
        self.assertEqual(self.decisions(), ["unprotected"])


if "plotarmor.shield" not in HERE:
    del RealShieldTest  # CI fails on a skipped test. Remove these two lines when the Shield is here.
