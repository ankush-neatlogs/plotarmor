"""Which runs are due for receipts, and what the receipts of many runs say together."""

from __future__ import annotations

import hashlib
import json
import unittest

from plotarmor.contract import ContractError, Status
from plotarmor.receipts import DEFAULT_RULES, ReceiptReport, Sample, SamplingRule, check_messages, report
from tests.receipts_support import R50, recorded

RUNS = [f"run-{i}" for i in range(2000)]
GOOD = "I refunded $50 for order-1042."


class SamplingTest(unittest.TestCase):
    def test_anyone_can_recompute_the_sample(self) -> None:
        rule = SamplingRule("window-7", 500, 10)
        sample = rule.sample(RUNS)

        def number(run_id: str) -> int:
            return int(hashlib.sha256(f"window-7\n{run_id}".encode()).hexdigest(), 16)

        by_hand = sorted((r for r in RUNS if number(r) / 2**256 < 0.05), key=number)
        self.assertEqual(list(sample.run_ids), by_hand)
        self.assertTrue(60 < len(by_hand) < 140)
        self.assertEqual(sample, rule.sample(reversed(RUNS)))
        self.assertEqual(sample, Sample.from_dict(json.loads(json.dumps(sample.to_dict()))))
        self.assertNotEqual(sample.run_ids, SamplingRule("window-8", 500, 10).sample(RUNS).run_ids)

    def test_the_minimum(self) -> None:
        rule = SamplingRule("w", 0, 5)
        self.assertEqual(len(rule.sample(RUNS).run_ids), 5)
        self.assertEqual(set(rule.sample(RUNS[:3]).run_ids), set(RUNS[:3]))
        self.assertEqual(rule.sample([]).run_ids, ())
        with self.assertRaises(ContractError):
            Sample(rule, 10, "0" * 64, ("run-1",))

    def test_a_run_that_is_due_stays_due_when_the_window_grows(self) -> None:
        rule = SamplingRule("w", 1000, 20)
        due = {run_id for run_id in RUNS if rule.due(run_id)}
        for count in (1, 10, 100, 2000):
            covered = RUNS[:count]
            self.assertLessEqual(due & set(covered), set(rule.sample(covered).run_ids))
        self.assertTrue(all(map(SamplingRule("w", 10_000, 1).due, RUNS)))

    def test_high_risk_runs_are_listed_apart(self) -> None:
        rule = SamplingRule("w", 0, 5)
        inside = rule.sample(RUNS).run_ids[0]
        outside = next(run_id for run_id in RUNS if run_id not in rule.sample(RUNS).run_ids)
        sample = rule.sample(RUNS, high_risk=[inside, outside])
        self.assertEqual((len(sample.run_ids), sample.high_risk_run_ids), (5, (outside,)))
        coverage = sample.coverage(total_runs=2100)
        self.assertEqual((coverage.covered_runs, coverage.sampled_runs), (2000, 5))
        with self.assertRaises(ContractError):
            rule.sample(RUNS, high_risk=["run-of-another-window"])


class ReportTest(unittest.TestCase):
    def test_counts_and_status(self) -> None:
        messages = [
            GOOD,
            "I refunded $60 for order-1042. The moon is green.",
            "I closed ticket-7. I refunded order-1042.",
        ]
        runs = [recorded(message, [R50], run_id=f"run-{i}") for i, message in enumerate(messages)]
        done = report("org-demo", "project-demo", check_messages(runs, DEFAULT_RULES))
        counts = {(c.type, c.required): (c.proven, c.contradicted, c.unproven) for c in done.counts}
        self.assertEqual(counts, {("refund_completed", True): (2, 1, 0), ("ticket_closed", False): (0, 1, 0)})
        self.assertEqual((len(done.contradicted), done.result.status), (2, Status.NOT_MET))
        self.assertEqual([text.quote.text for text in done.open_texts], ["The moon is green."])
        self.assertEqual(done, ReceiptReport.from_dict(json.loads(json.dumps(done.to_dict()))))

    def test_a_sampled_run_without_receipts_is_no_pass(self) -> None:
        checked = check_messages([recorded(GOOD, [R50], run_id="run-0")], DEFAULT_RULES)
        whole = SamplingRule("w", 10_000, 1).sample(["run-0"])
        self.assertEqual(report("org-demo", "project-demo", checked, whole).result.status, Status.MET)
        short = SamplingRule("w", 10_000, 1).sample(["run-0", "run-1"])
        done = report("org-demo", "project-demo", checked, short)
        self.assertEqual(done.result.status, Status.NOT_ASSESSED)
        self.assertEqual(done.checks[-1].missing, ("receipts of run-1",))
        self.assertEqual(report("org-demo", "project-demo", []).result.status, Status.NOT_ASSESSED)

    def test_runs_of_another_tenant_are_refused(self) -> None:
        checked = check_messages([recorded(GOOD, [R50])], DEFAULT_RULES)
        with self.assertRaises(ContractError):
            report("org-demo", "project-other", checked)
        with self.assertRaises(ContractError):
            report("org-demo", "project-demo", [*checked, *checked])


if __name__ == "__main__":
    unittest.main()
