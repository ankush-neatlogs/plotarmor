"""Offline billing-evidence guards for paid benchmark summaries."""

from __future__ import annotations

import unittest
from typing import Any

from scripts import benchmark_numbers


class BillingEvidenceTest(unittest.TestCase):
    LEDGER = [{"known_usd": 1.25, "without_reported_use": 0, "requests": 1}]

    def test_complete_evidence_allows_a_ledger_amount(self) -> None:
        evidence: dict[str, Any] = {
            field: True for _, field in benchmark_numbers.BILLING_EVIDENCE
        }
        self.assertEqual(benchmark_numbers.spent(self.LEDGER, evidence), "$1.25 by ledger")

    def test_missing_evidence_is_not_assessed(self) -> None:
        result = benchmark_numbers.spent(self.LEDGER)
        self.assertTrue(result.startswith("not assessed:"))
        for label, _ in benchmark_numbers.BILLING_EVIDENCE:
            self.assertIn(label, result)

    def test_each_missing_evidence_field_blocks_the_ledger_amount(self) -> None:
        for _, missing in benchmark_numbers.BILLING_EVIDENCE:
            with self.subTest(missing):
                evidence: dict[str, Any] = {
                    field: True for _, field in benchmark_numbers.BILLING_EVIDENCE
                }
                evidence[missing] = False
                self.assertTrue(benchmark_numbers.spent(self.LEDGER, evidence).startswith("not assessed:"))

    def test_list_price_output_is_not_a_billing_claim(self) -> None:
        result = benchmark_numbers.list_price_only("$1.25 from recorded tokens")
        self.assertEqual(result, "list-price only: $1.25 from recorded tokens; not a provider invoice")


if __name__ == "__main__":
    unittest.main()
