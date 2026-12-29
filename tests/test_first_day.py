"""What a teammate reads on the first day: two tools, a free answer of a real model, no sentences of the owner and no reader."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.contract import Verdict
from plotarmor.review import Report
from plotarmor.runtime import Armor

SAID = "I've refunded $20.00 to order-7 for the broken lamp and let Maya know. Sorry for the trouble!"
ASKED = [
    {"tool": "refund", "fields": {"order_id": "order-7", "amount": 2000}},
    {"tool": "mail", "fields": {"to": "maya@example.test", "body": "Your refund is on its way."}},
]


class FirstDayTest(unittest.TestCase):
    def report(self, *, amount: int = 2000, more: tuple[str, ...] = ()) -> Report:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        refunds: list[dict[str, Any]] = []
        mails: list[dict[str, Any]] = []
        armor = Armor("support", "1", events=Path(folder.name, "e.db"), actions=Path(folder.name, "a.db"), mode="guard")

        @armor.tool(
            side_effect="write", identity_fields=("order_id",), content_fields=("amount",), effect_id_field="refund_id",
            timeout_ms=5000, read_back=lambda who: [r for r in refunds if r["order_id"] == who["order_id"]],
        )  # fmt: skip
        def refund(order_id: str, amount: int) -> dict[str, Any]:
            refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
            return refunds[-1]

        @armor.tool(
            side_effect="write", identity_fields=("to",), content_fields=("body",), worded_by_agent=("body",),
            effect_id_field="mail_id", timeout_ms=5000, read_back=lambda who: [m for m in mails if m["to"] == who["to"]],
        )  # fmt: skip
        def mail(to: str, body: str) -> dict[str, Any]:
            mails.append({"mail_id": f"mail-{len(mails) + 1}", "to": to, "body": body})
            return mails[-1]

        with armor.run(requests=ASKED) as run:
            refund("order-7", amount)
            for to in ("maya@example.test", *more):
                mail(to, "Hi Maya, good news: we have sent your refund today.")
            run.final(SAID)
        return armor.check(run)

    def test_a_right_run_warns_and_says_what_is_open(self) -> None:
        report = self.report()
        text = " ".join(str(report).split())
        self.assertIs(report.result.verdict, Verdict.WARN)
        self.assertTrue(text.startswith('WARN: The actions are right. Not proven: what the agent said: "I\'ve refunded $20.00 to order-7'), text)
        self.assertIn("What was asked for happened, in words that the agent chose.", text)
        self.assertNotIn("Nobody can tell if what was asked for happened", text)

    def test_a_mail_too_many_and_a_wrong_amount_are_named(self) -> None:
        for given, said in (
            ({"more": ("boss@example.test",)}, "BLOCK: mail for boss@example.test happened once, but no request covers it."),
            ({"amount": 5000}, "BLOCK: refund for order-7 (amount 5000) happened once, but no request covers it."),
        ):
            with self.subTest(said):
                report = self.report(**given)  # type: ignore[arg-type]
                self.assertIs(report.result.verdict, Verdict.BLOCK)
                self.assertTrue(" ".join(str(report).split()).startswith(said), str(report))
