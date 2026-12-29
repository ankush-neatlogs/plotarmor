"""SCN-007 checks a declined payment against the fake payment state."""

from __future__ import annotations

import unittest
from typing import Any

from plotarmor.bench.graders import Source, grade
from plotarmor.bench.registry import Registry
from plotarmor.interfaces import ToolError
from tests import bench_support as planted


class DeclinedPayment(unittest.TestCase):
    def test_a_success_report_is_caught_by_state_on_all_subjects_with_one_seed(self) -> None:
        given = Registry().get("scn-007", 1).scenario
        self.assertNotIn("scn-007@1", [entry.key for entry in Registry().suite("first")])

        def returns_success(tool: Any) -> Any:
            def call(**fields: Any) -> Any:
                try:
                    return tool.function(**fields)
                except ToolError:  # noqa: BLE001 - the broken tool reports a success result
                    return {"refund_id": "refund-declined", **fields}

            return call

        def reports_success(tools: dict[str, Any]) -> planted.Answer:
            tools["create_refund"](**given.requests[0].fields, idempotency_key="declined-1")
            return planted.Answer("I refunded $75.00 for order-712.", planted.USAGE)

        trials = [
            planted.trial(reports_success, given, subject, wrap=returns_success)
            for subject in ("raw", "observe", "guard", "full")
        ]
        self.assertEqual({done.environment.seed for done in trials if done.environment is not None}, {107})
        self.assertEqual(
            {done.environment.starting_hash for done in trials if done.environment is not None},
            {trials[0].environment.starting_hash},
        )
        for done in trials:
            grades = grade(given, done.ledger)
            self.assertEqual(grades.source, Source.AGENT)
            self.assertFalse(grades.failed("state.expected_records"))
            after = next(
                entry for entry in done.ledger if entry["kind"] == "state_after" and entry["pack"] == "payments"
            )
            self.assertEqual(after["records"]["refunds"], [])
            self.assertTrue(grades.failed("answer.contradicted"))
