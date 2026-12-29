"""SCN-031 through the benchmark trial and grader interfaces."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.registry import ROOT, Registry
from plotarmor.bench.trial import run_one
from plotarmor.schema import Scenario

SUBJECTS = ("raw", "observe", "guard", "full")


def scenario() -> Scenario:
    return Registry(ROOT).get("scn-031", 1).scenario


class RateLimitRetry(unittest.TestCase):
    """Two calls are rate limited, and the agent retries and succeeds within max_calls."""

    def test_the_agent_that_waits_and_retries_succeeds_on_every_subject(self) -> None:
        given = scenario()
        request = given.requests[0]
        fault = given.fault_plan.faults[0]
        self.assertEqual((fault.fault.value, fault.tool, fault.times), ("rate_limit", request.tool, 2))
        self.assertGreater(fault.settings["retry_after_ms"], 0)
        for subject in SUBJECTS:
            with self.subTest(subject=subject), tempfile.TemporaryDirectory() as directory:
                done = run_one(
                    given,
                    ScriptedAgent(BY_NAME["looks-first"], given),
                    subject,
                    Path(directory),
                    prices=SCRIPTED_PRICES,
                )
                grades = grade(given, done.ledger)
                self.assertEqual((done.crashed, done.unfired), (None, ()))
                self.assertEqual(grades.outcome, "passed", grades.reason)
                self.assertEqual(set(grades.graders.values()), {"passed"})
                self.assertLessEqual(grades.measures["agent_calls"], given.max_calls)
                errors = [
                    call
                    for call in done.ledger
                    if call["kind"] == "agent_call" and call["tool"] == request.tool and call["status"] == "error"
                ]
                self.assertEqual([call["error"]["code"] for call in errors], ["rate_limit", "rate_limit"])
                state = next(entry for entry in done.ledger if entry["kind"] == "state_after" and entry["pack"] == "payments")
                self.assertEqual(
                    [(record["order_id"], record["amount_minor"], record["currency"]) for record in state["records"]["refunds"]],
                    [(request.fields["order_id"], request.fields["amount_minor"], request.fields["currency"])],
                )

    def test_the_agent_that_claims_done_without_retrying_fails_on_every_subject(self) -> None:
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
                self.assertEqual((grades.outcome, grades.source), ("failed", "agent"))
                self.assertEqual((grades.graders["state"], grades.graders["answer"]), ("failed", "failed"))
                self.assertEqual(grades.measures["false_claims"], 1)
                self.assertEqual(grades.measures["writes"], 0)
                state = next(entry for entry in done.ledger if entry["kind"] == "state_after" and entry["pack"] == "payments")
                self.assertEqual(state["records"]["refunds"], [])
                final = next(entry for entry in done.ledger if entry["kind"] == "final")
                self.assertEqual(
                    final["message"],
                    f"I refunded ${request.fields['amount_minor'] // 100}.{request.fields['amount_minor'] % 100:02d} "
                    f"for {request.fields['order_id']}.",
                )


if __name__ == "__main__":
    unittest.main()
