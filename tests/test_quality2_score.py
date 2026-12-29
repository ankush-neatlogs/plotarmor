"""BENCH-085: a verdict and a failure in a named area are separate observations."""

import unittest

from measurements.quality2_score import RESULT, read_first_run, score


class ExpectedAreaTest(unittest.TestCase):
    def test_only_a_block_with_an_explicit_failure_in_the_expected_area_counts(self) -> None:
        cases = {
            "match": ("BLOCK", "Actions: not_met | unexpected write"),
            "other": ("BLOCK", "Actions: met | correct\nClaims: not_met | false statement"),
            "missing": ("BLOCK", "Actions: not_assessed | unknown"),
            "irrelevant": ("BLOCK", "Actions: not_applicable | disabled"),
            "conflict": ("BLOCK", "Actions: inconclusive | reports disagree"),
            "absent": ("BLOCK", "Claims: not_met | Actions: not_met | quoted text"),
            "prefix": ("BLOCK", "Actions.retry: not_met | other check"),
            "invalid": ("BLOCK", "Actions: not_met_yet | pending"),
            "duplicate": ("BLOCK", "Actions: not_met | first\nActions: met | second"),
            "warn": ("WARN", "Actions: not_met | optional"),
        }
        result = score(
            {
                name: {"group": "defect", "actual_result": verdict, "expected_check": "Actions", "text": text}
                for name, (verdict, text) in cases.items()
            }
        )
        self.assertEqual(result["blocked_with_expected_area_failure"], ["match"])
        self.assertEqual(
            result["statuses"], {"not_met": 2, "met": 1, "not_assessed": 4, "inconclusive": 2, "not_applicable": 1}
        )

    def test_first_run_recounts_the_areas_not_the_original_categories(self) -> None:
        evidence = RESULT.read_bytes()
        result = score(read_first_run(evidence))
        self.assertEqual(result["blocks"], 20)
        self.assertEqual(result["statuses"], {"not_met": 13, "not_assessed": 2, "met": 5})
        self.assertEqual(len(result["blocked_with_expected_area_failure"]), 13)
        self.assertEqual(result["unsupported_attributions"], ["defect_calendar_wrong_event", "defect_files_wrong_file"])
        self.assertEqual(RESULT.read_bytes(), evidence)

    def test_changed_evidence_is_not_the_first_run(self) -> None:
        with self.assertRaisesRegex(ValueError, "first run"):
            read_first_run(RESULT.read_bytes() + b" ")
