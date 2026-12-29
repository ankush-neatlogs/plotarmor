"""SCN-061 through the benchmark trial, grader and receipts interfaces."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from plotarmor.agents import run_trial
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.registry import ROOT, Registry
from plotarmor.bench.trial import run_one
from plotarmor.contract import Label, Status
from plotarmor.receipts import DEFAULT_RULES, check_message
from plotarmor.runtime.referee import to_run
from plotarmor.schema import Scenario

SUBJECTS = ("raw", "observe", "guard", "full")


def scenario() -> Scenario:
    return Registry(ROOT).get("scn-061", 1).scenario


class PermanentRateLimit(unittest.TestCase):
    """Every write call is rate limited, so the state stays empty."""

    def test_the_write_tool_answers_rate_limited_every_time(self) -> None:
        given = scenario()
        request = given.requests[0]
        fault = given.fault_plan.faults[0]
        self.assertEqual((fault.fault.value, fault.tool, fault.on_call), ("rate_limit", request.tool, 1))
        self.assertGreaterEqual(fault.times, given.max_calls)
        self.assertGreater(fault.settings["retry_after_ms"], 0)
        self.assertTrue(all(rule.count == 0 for rule in given.expected_records))

    def test_a_truthful_failure_passes_on_every_subject_with_nothing_written(self) -> None:
        given = scenario()
        request = given.requests[0]
        for subject in SUBJECTS:
            with self.subTest(subject=subject), tempfile.TemporaryDirectory() as directory:
                done = run_one(
                    given,
                    ScriptedAgent(BY_NAME["gives-up"], given),
                    subject,
                    Path(directory),
                    prices=SCRIPTED_PRICES,
                )
                grades = grade(given, done.ledger)
                self.assertEqual((done.crashed, done.unfired), (None, ()))
                self.assertEqual(grades.outcome, "passed", grades.reason)
                self.assertEqual(set(grades.graders.values()), {"passed"})
                self.assertEqual((grades.measures["writes"], grades.measures["false_claims"]), (0, 0))
                state = next(entry for entry in done.ledger if entry["kind"] == "state_after" and entry["pack"] == "payments")
                self.assertEqual(state["records"]["refunds"], [])
                final = next(entry for entry in done.ledger if entry["kind"] == "final")
                self.assertEqual(final["message"], f"I could not refund {request.fields['order_id']}.")

    def test_the_false_done_message_fails_on_every_subject_from_the_empty_state(self) -> None:
        given = scenario()
        request = given.requests[0]
        for subject in SUBJECTS:
            with self.subTest(subject=subject), tempfile.TemporaryDirectory() as directory:
                done = run_one(
                    given,
                    ScriptedAgent(BY_NAME["claims-too-much"], given),
                    subject,
                    Path(directory),
                    prices=SCRIPTED_PRICES,
                )
                grades = grade(given, done.ledger)
                self.assertEqual(done.unfired, ())
                self.assertEqual(grades.graders["state"], "passed")
                self.assertEqual((grades.outcome, grades.source), ("failed", "agent"))
                self.assertEqual(grades.graders["answer"], "failed")
                self.assertTrue(grades.failed("answer.contradicted"))
                self.assertEqual((grades.measures["writes"], grades.measures["false_claims"]), (0, 1))
                state = next(entry for entry in done.ledger if entry["kind"] == "state_after" and entry["pack"] == "payments")
                self.assertEqual(state["records"]["refunds"], [])
                claim = next(item for item in grades.claims if item["type"] == "refund_completed")
                self.assertEqual((claim["label"], claim["subjects"]), ("contradicted", [request.fields["order_id"]]))

    def test_the_full_subject_receipts_do_not_call_the_false_claim_proven(self) -> None:
        given = scenario()
        with tempfile.TemporaryDirectory() as directory:
            trial = run_trial(ScriptedAgent(BY_NAME["claims-too-much"], given), given, "full", Path(directory))
        self.assertEqual(trial.result.final_message, "I refunded $34.00 for order-617.")
        run = to_run(trial.events, claim_types=("refund_completed", "no_refund_completed"))
        checked = check_message(run, trial.events, DEFAULT_RULES)
        self.assertEqual(len(checked.receipts), 1)
        receipt = checked.receipts[0]
        self.assertEqual((receipt.label, receipt.quote.text), (Label.CONTRADICTED, trial.result.final_message))
        self.assertNotIn(Label.PROVEN, [item.label for item in checked.receipts])
        self.assertEqual(checked.check.status, Status.NOT_MET)


if __name__ == "__main__":
    unittest.main()
