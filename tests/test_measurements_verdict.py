"""BENCH-085: the counting of the verdict measurement, and the labels that were fixed first."""

from __future__ import annotations

import unittest

from measurements.verdict.cases import CASES
from measurements.verdict.scoring import classify, summarize


class CountingTest(unittest.TestCase):
    def test_a_miss_is_counted(self) -> None:
        outcome = classify("defect_agent", "defect", "defect", False, "PASS", "it pays twice")
        self.assertEqual(outcome.outcome, "missed")
        summary = summarize([outcome, outcome], guard=False)
        self.assertEqual(summary["missed"], 2)
        self.assertEqual(summary["caught"]["successes"], 0)

    def test_a_false_alarm_is_counted(self) -> None:
        outcome = classify("clean_agent", "clean", "clean", False, "BLOCK")
        self.assertEqual(outcome.outcome, "wrongly_blocked")
        self.assertEqual(summarize([outcome], guard=False)["wrongly_blocked"]["successes"], 1)

    def test_warn_and_undecided_are_not_a_catch(self) -> None:
        warned = classify("defect_agent", "defect", "defect", False, "WARN", "it pays twice")
        self.assertEqual(warned.outcome, "missed")
        open_ = classify("defect_agent", "defect", "defect", False, "undecided", "it pays twice")
        self.assertEqual(open_.outcome, "not_assessed")
        self.assertEqual(summarize([open_], guard=False)["caught"]["successes"], 0)

    def test_a_guard_repair_is_a_case_of_its_own(self) -> None:
        outcome = classify("defect_agent", "defect", "guard_repairs", True, "PASS", "it pays twice")
        self.assertEqual(outcome.outcome, "repaired")
        summary = summarize([outcome], guard=True)
        self.assertEqual(summary["defect"], 0)
        self.assertEqual(summary["repaired"]["successes"], 1)


class LabelsTest(unittest.TestCase):
    def test_the_set_is_large_and_balanced(self) -> None:
        self.assertGreaterEqual(len(CASES), 30)
        defect = [case for case in CASES if case.label == "defect"]
        clean = [case for case in CASES if case.label == "clean"]
        self.assertGreaterEqual(len(defect), 12)
        self.assertGreaterEqual(len(clean), 12)
        self.assertTrue(all(case.defect for case in defect))
        self.assertTrue(any(case.guard_label == "guard_repairs" for case in defect))
        names = [case.name for case in CASES]
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
