"""BENCH-084: the counting of the ToolCert measurement, and the labels that were fixed first."""

from __future__ import annotations

import unittest
from dataclasses import replace

from measurements.toolcert import first_cases
from measurements.toolcert.cases import CASES
from measurements.toolcert.scoring import classify, summarize
from plotarmor.toolcert import certify


class CountingTest(unittest.TestCase):
    def test_a_miss_is_counted(self) -> None:
        outcome = classify("broken_tool", "payments", "broken", "met", (), "idempotency", "the key is ignored")
        self.assertEqual(outcome.outcome, "missed")
        summary = summarize([outcome])
        self.assertEqual(summary["missed"], 1)
        self.assertEqual(summary["caught"]["successes"], 0)

    def test_a_false_alarm_is_counted(self) -> None:
        outcome = classify("good_tool", "payments", "good", "not_met", ("schema",))
        self.assertEqual(outcome.outcome, "wrongly_blocked")
        self.assertEqual(summarize([outcome])["wrongly_blocked"]["successes"], 1)

    def test_not_assessed_is_never_a_catch(self) -> None:
        for status in ("not_assessed", "inconclusive"):
            outcome = classify("broken_tool", "payments", "broken", status, (), "idempotency")
            self.assertEqual(outcome.outcome, status)
            summary = summarize([outcome])
            self.assertEqual(summary["caught"]["successes"], 0)
            self.assertEqual(summary["not_assessed_broken"], 1)

    def test_the_wrong_reason_is_counted_apart(self) -> None:
        outcome = classify("broken_tool", "payments", "broken", "not_met", ("output",), "idempotency")
        self.assertEqual(outcome.outcome, "caught_wrong_reason")
        summary = summarize([outcome])
        self.assertEqual(summary["caught"]["successes"], 0)
        self.assertEqual(summary["caught_wrong_reason"], 1)
        self.assertEqual(summary["caught_any_reason"]["successes"], 1)


class LabelsTest(unittest.TestCase):
    def test_the_set_is_large_and_balanced(self) -> None:
        self.assertGreaterEqual(len(CASES), 60)
        broken = [case for case in CASES if case.label == "broken"]
        good = [case for case in CASES if case.label == "good"]
        self.assertGreaterEqual(len(broken), 25)
        self.assertGreaterEqual(len(good), 25)
        self.assertTrue(all(case.defect for case in broken))
        self.assertTrue(all(case.defect is None for case in good))
        self.assertGreaterEqual(len({case.domain for case in CASES}), 6)
        self.assertTrue(any(case.expected_caught is False for case in broken))
        names = [case.name for case in CASES]
        self.assertEqual(len(names), len(set(names)))


class DevelopmentSetTest(unittest.TestCase):
    """These tools shaped the rules of ToolCert, so this is no measurement. It keeps what was learned."""

    # Good tools by their label that do break their definition: docs/measurements.md says how.
    IGNORES_KEY = {"pay_charge_natural", "pay_refund_none_declared", "mail_send_none_declared", "stock_reserve_natural"}
    TAKES_1001 = {
        "ticket_update_natural", "ticket_close_destructive", "cal_move_natural", "cal_cancel_destructive",
        "file_delete_destructive", "db_update_natural", "db_delete_destructive",
    }  # fmt: skip

    def test_no_broken_tool_is_certified_and_no_good_one_is_refused(self) -> None:
        for name, cases, refused in (("first", first_cases.CASES, self.IGNORES_KEY | self.TAKES_1001), ("changed", CASES, set())):
            for case in cases:
                with self.subTest(name, tool=case.name):
                    # The waiting after the last call is for real systems.
                    result = certify(replace(case.make(), now_ms=lambda: 0, wait_ms=lambda ms: None))
                    result.verify()
                    good = case.label == "good" and case.name not in refused
                    self.assertEqual(result.status, "met" if good else "not_met", result.text())
                    if case.expected_check is not None:
                        self.assertEqual(result.check(case.expected_check).status, "not_met", result.text())


if __name__ == "__main__":
    unittest.main()
