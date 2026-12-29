"""Offline billing-evidence guards for paid benchmark summaries."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from scripts import benchmark_numbers

ROOT = Path(__file__).resolve().parents[1]


class BillingEvidenceTest(unittest.TestCase):
    LEDGER = [{"known_usd": 1.25, "without_reported_use": 0, "requests": 1}]

    def evidence(self, **changes: Any) -> dict[str, Any]:
        evidence: dict[str, Any] = {
            field: True for _, field in benchmark_numbers.BILLING_EVIDENCE
        }
        evidence.update(
            {
                "ledger_status": "reconciled",
                "successes": 1,
                "successful_run_ids": ["run-1"],
                "reconciled_run_ids": ["run-1"],
            }
        )
        evidence.update(changes)
        return evidence

    def test_complete_evidence_allows_a_ledger_amount(self) -> None:
        self.assertEqual(benchmark_numbers.spent(self.LEDGER, self.evidence()), "$1.25 by ledger")
        self.assertEqual(benchmark_numbers.cost_per_success(self.LEDGER, self.evidence()), "$1.25 per success")

    def test_missing_evidence_is_not_assessed(self) -> None:
        result = benchmark_numbers.spent(self.LEDGER)
        self.assertTrue(result.startswith("not assessed:"))
        for label, _ in benchmark_numbers.BILLING_EVIDENCE:
            self.assertIn(label, result)

    def test_each_missing_evidence_field_blocks_the_ledger_amount(self) -> None:
        for _, missing in benchmark_numbers.BILLING_EVIDENCE:
            with self.subTest(missing):
                evidence = self.evidence(**{missing: False})
                self.assertTrue(benchmark_numbers.spent(self.LEDGER, evidence).startswith("not assessed:"))

    def test_false_or_zero_success_denominator_is_not_assessed(self) -> None:
        for denominator in (False, 0, -1, 1.0, "1"):
            with self.subTest(denominator):
                result = benchmark_numbers.spent(self.LEDGER, self.evidence(successes=denominator))
                self.assertIn("success denominator", result)

    def test_success_denominator_must_match_reconciled_run_evidence(self) -> None:
        cases = (
            {"successful_run_ids": []},
            {"successful_run_ids": ["run-1", "run-2"]},
            {"reconciled_run_ids": ["run-2"]},
            {"successful_run_ids": ["run-1", "run-1"]},
        )
        for changes in cases:
            with self.subTest(changes):
                result = benchmark_numbers.spent(self.LEDGER, self.evidence(**changes))
                self.assertIn("success denominator", result)

    def test_stale_ledger_rows_are_not_assessed(self) -> None:
        result = benchmark_numbers.spent(
            [{**self.LEDGER[0], "stale": True}], self.evidence()
        )
        self.assertIn("stale ledger", result)

    def test_conflicting_status_fields_are_not_assessed(self) -> None:
        for changes in (
            {"ledger_status": "reconciled", "evidence_status": "stale"},
            {"ledger_status": "reconciled", "status": "conflict"},
        ):
            with self.subTest(changes):
                result = benchmark_numbers.spent(self.LEDGER, self.evidence(**changes))
                self.assertTrue(result.startswith("not assessed:"))
                self.assertTrue("stale ledger" in result or "conflicting ledger" in result)

    def test_negative_ledger_amount_is_not_assessed(self) -> None:
        result = benchmark_numbers.spent(
            [{**self.LEDGER[0], "known_usd": -1.25}], self.evidence()
        )
        self.assertIn("invalid ledger rows", result)

    def test_duplicate_ledger_digest_is_not_assessed(self) -> None:
        row = {**self.LEDGER[0], "sha256": "same"}
        result = benchmark_numbers.spent([row, dict(row)], self.evidence())
        self.assertIn("duplicate ledger rows", result)

    def test_conflicting_ledger_rows_are_not_assessed(self) -> None:
        rows = [
            {"known_usd": 1.25, "without_reported_use": 0, "requests": 1, "sha256": "same"},
            {"known_usd": 2.50, "without_reported_use": 0, "requests": 1, "sha256": "same"},
        ]
        result = benchmark_numbers.spent(rows, self.evidence())
        self.assertIn("conflicting ledger", result)

    def test_missing_reservation_or_usage_evidence_is_not_assessed(self) -> None:
        for field in ("reservation_identity", "matched_usage"):
            with self.subTest(field):
                result = benchmark_numbers.spent(self.LEDGER, self.evidence(**{field: False}))
                self.assertIn("missing", result)

    def test_list_price_output_is_not_a_billing_claim(self) -> None:
        result = benchmark_numbers.list_price_only("$1.25 from recorded tokens")
        self.assertEqual(result, "list-price only: $1.25 from recorded tokens; not a provider invoice")

    def test_renderer_passes_billing_evidence_to_paid_ledger_rows(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / "measurements", root / "measurements")
            path = root / "measurements/saferetry/results/astra-ledgers.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["billing_evidence"] = self.evidence()
            for ledger in data["ledgers"]:
                ledger["without_reported_use"] = 0
            path.write_text(json.dumps(data), encoding="utf-8")
            model = benchmark_numbers.Pairs(root, *benchmark_numbers.SAFERETRY[3])
            self.assertEqual(model.spend, "$18.20 by ledger")

    def test_renderer_propagates_ledger_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / "measurements", root / "measurements")
            path = root / "measurements/saferetry/results/astra-ledgers.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["billing_evidence"] = self.evidence(ledger_status="conflict")
            path.write_text(json.dumps(data), encoding="utf-8")
            model = benchmark_numbers.Pairs(root, *benchmark_numbers.SAFERETRY[3])
            self.assertIn("conflicting ledger", model.spend)

    def test_published_renderer_passes_billing_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / "measurements", root / "measurements")
            path = root / "measurements/acid_bench/results/deepseek-1214.run.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["billing_evidence"] = self.evidence()
            path.write_text(json.dumps(data), encoding="utf-8")
            row = benchmark_numbers.published(root, "acid_bench", "ACID-Bench")(
                "Clean recovery after a fault", "strict", "[A]"
            )
            self.assertEqual(row[-2], "$5.80 by ledger")


if __name__ == "__main__":
    unittest.main()
