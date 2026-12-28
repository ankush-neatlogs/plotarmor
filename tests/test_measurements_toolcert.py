"""BENCH-084: the counting of the ToolCert measurement, and the labels that were fixed first."""

from __future__ import annotations

import unittest

from measurements.toolcert.cases import CASES
from measurements.toolcert.scoring import classify, summarize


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


if __name__ == "__main__":
    unittest.main()
