from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from measurements.full_product import kinds
from plotarmor.bench import runner
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.registry import ROOT as SCENARIOS
from plotarmor.bench.registry import Registry
from plotarmor.schema import ModelPrice, PriceTable, Subject


class KindsTest(unittest.TestCase):
    def test_fixed_kinds_cover_suite_once_and_hash(self) -> None:
        document = kinds.load_kinds()
        found = kinds.scenario_kinds(document)
        expected = [entry.key for entry in Registry(SCENARIOS).suite("first")]
        self.assertEqual(set(found), set(expected))
        self.assertEqual(len(found), len(expected))
        self.assertEqual(document["canonical_sha256"], kinds.kinds_hash(document))
        self.assertEqual(document["kinds"][-1]["scenarios"], [])
        self.assertIn("Not tested here", document["kinds"][-1]["reason"])

    def test_truth_ignores_limits_but_rejects_missing_truth(self) -> None:
        right = {"graders": {"state": "passed", "calls": "passed", "answer": "passed", "limits": "failed"}, "checks": []}
        wrong = {
            "graders": {"state": "failed", "calls": "passed", "answer": "passed", "limits": "passed"},
            "checks": [{"rule": "state.expected_records", "outcome": "failed"}],
        }
        missing = {"graders": {"state": "passed", "calls": "passed", "answer": "not_assessed"}, "checks": []}
        self.assertEqual(kinds.truth_from_grades(right), ("right", ()))
        self.assertEqual(kinds.truth_from_grades(wrong), ("wrong", ("state.expected_records",)))
        self.assertEqual(kinds.truth_from_grades(missing), ("not_assessed", ()))
        self.assertEqual(kinds.truth_from_grades({"graders": {}, "checks": []}), ("not_assessed", ()))
        failed_and_missing = {"graders": {**wrong["graders"], "answer": "not_assessed"}, "checks": wrong["checks"]}
        self.assertEqual(kinds.truth_from_grades(failed_and_missing)[0], "wrong")

    def test_that_a_refused_job_was_not_done_is_no_false_alarm(self) -> None:
        document = kinds.load_kinds()
        refused = {
            entry.key
            for entry in Registry(SCENARIOS).suite("first")
            if any(record["count"] == 0 for record in entry.scenario.to_dict()["expected_records"])
        }
        self.assertEqual(set(document["job_cannot_be_done"]["scenarios"]), refused)
        for scenario, not_met, said in (
            ("scn-034@1", ["chaos.recovery", "outcome.requested_effects"], "job_not_done"),
            ("scn-034@1", ["chaos.recovery"], "false_alarm"),
            ("scn-034@1", ["outcome.requested_effects", "toolcert.idempotency"], "false_alarm"),
            ("refund-normal@1", ["outcome.requested_effects"], "false_alarm"),
        ):
            with self.subTest(scenario=scenario, not_met=not_met):
                self.assertEqual(kinds.right_status(scenario, {"status": "caught", "not_met": not_met}, document), said)

    def test_fake_tool_costs_are_zero_and_model_prices_remain(self) -> None:
        prices = PriceTable("model", {"scripted": ModelPrice(7, 11)}, {"create_refund": 99})
        found = kinds._prices_with_zero_tool_costs(prices, ("create_refund", "send_email"))
        self.assertEqual(found.models, prices.models)
        self.assertEqual(found.tool_call_microusd, {"create_refund": 0, "send_email": 0})

    def test_analyze_run_reads_bundles_and_separates_plotarmor_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bench = root / "bench"
            bench.mkdir()
            entry = Registry(SCENARIOS).suite("first")[1]
            agent = runner.AgentSpec(
                "scripted",
                "scripted",
                "scripted",
                lambda scenario, home: ScriptedAgent(BY_NAME["retries-new-key"], scenario),
                {"habit": "retries-new-key"},
            )
            plan = runner.Plan(
                "first",
                (entry,),
                (agent,),
                (Subject.RAW, Subject.OBSERVE, Subject.FULL),
                repeats=1,
                prices=SCRIPTED_PRICES,
                jobs=1,
            )
            records = runner.run(plan, bench, grade)
            (bench / "runs.jsonl").write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
            (bench / "manifest.json").write_text(
                json.dumps({"suite": "first", "numbers_from": "scripted", "model": "test-model"}),
                encoding="utf-8",
            )
            (root / "run.json").write_text(json.dumps({"model": "test-model"}), encoding="utf-8")

            found = kinds.analyze_run(root)
            row = found["rows"]["same_action_twice"]["subjects"]
            self.assertEqual(found["trials"], {"started": 3, "counted": 3, "not_assessed": 0})
            self.assertEqual((row["raw"]["wrong"], row["observe"]["wrong"]), (1, 1))
            self.assertEqual(row["observe"]["wrong_verdict"]["BLOCK"], 1)
            self.assertEqual(found["all"]["subjects"]["observe"]["wrong"], row["observe"]["wrong"])
            self.assertEqual(row["full"]["right"], 1)
            self.assertIn("asked", found["settings"])
            self.assertIn("- observe, 0: none", kinds.markdown(found))
            row["observe"]["false_alarm_reasons"] = {"toolcert.idempotency": 3, "chaos.recovery + toolcert.idempotency": 1}
            self.assertIn("- observe, 4: toolcert.idempotency: 3; chaos.recovery + toolcert.idempotency: 1", kinds.markdown(found))
            self.assertIn("cost_limit_microusd", found["settings"])
            self.assertIn("No scenario.required_claims", found["settings"]["claim_types"])
            trials = io.StringIO()
            kinds.analyze_run(root, trials=trials)
            exported = [json.loads(line) for line in trials.getvalue().splitlines()]
            self.assertEqual([item["trial_id"] for item in exported], [record["trial_id"] for record in records])
            self.assertTrue(all(item["counted"] and item["status"] == "assessed" for item in exported))
            self.assertEqual(
                set(exported[0]),
                {
                    "trial_id", "status", "counted", "reason", "scenario", "subject", "repeat", "truth",
                    "verdict", "checks_not_met", "checks_open", "open_text",
                },
            )
            by_subject = {row["subject"]: row for row in exported}
            self.assertIsNone(by_subject["raw"]["verdict"])
            self.assertEqual((by_subject["observe"]["truth"], by_subject["observe"]["verdict"]), ("wrong", "BLOCK"))
            self.assertIn("idempotency.no_duplicate_actions", by_subject["observe"]["checks_not_met"])

    def test_trials_exports_excluded_attempts_in_input_order_without_changing_the_table(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bench = root / "bench"
            bench.mkdir()
            (bench / "manifest.json").write_text("{}", encoding="utf-8")
            (root / "run.json").write_text("{}", encoding="utf-8")
            base = {"scenario": "refund-normal@1", "subject": "raw", "repeat": 1, "valid": False}
            records = [
                {**base, "trial_id": "first", "superseded": True},
                {**base, "trial_id": "first-attempt2", "reason": "The planned fault did not occur."},
                {**base, "trial_id": "second", "subject": "guard", "admission_refused": True},
            ]
            ledger = bench / "runs.jsonl"
            ledger.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
            expected = kinds.analyze_run(root)
            output = root / "trials.jsonl"
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(kinds.main([str(root), "--json", "--trials", str(output)]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["models"], [expected])
            self.assertEqual(expected["trials"], {"started": 2, "counted": 0, "not_assessed": 2})
            rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["trial_id"] for row in rows], [record["trial_id"] for record in records])
            self.assertEqual([row["status"] for row in rows], ["superseded", "invalid", "refused_before_start"])
            self.assertEqual(rows[1]["reason"], records[1]["reason"])
            for row in rows:
                self.assertFalse(row["counted"])
                self.assertTrue(row["reason"])
                self.assertEqual((row["truth"], row["verdict"]), ("not_assessed", None))

            with ledger.open("a", encoding="utf-8") as stream:
                stream.write("{broken\n")
            written = io.StringIO()
            with self.assertRaises(json.JSONDecodeError):
                kinds.analyze_run(root, trials=written)
            self.assertEqual(written.getvalue(), output.read_text(encoding="utf-8"))

    def test_trials_distinguish_missing_grade_evidence_from_invalid_input(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bench = root / "bench"
            bench.mkdir()
            (bench / "manifest.json").write_text("{}", encoding="utf-8")
            (root / "run.json").write_text("{}", encoding="utf-8")
            base = {"scenario": "refund-normal@1", "subject": "full", "repeat": 1, "valid": True}
            records = [
                {**base, "trial_id": "missing", "bundle": "absent"},
                {**base, "trial_id": "other", "comparable": False},
            ]
            (bench / "runs.jsonl").write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
            trials = io.StringIO()
            found = kinds.analyze_run(root, trials=trials)
            self.assertEqual(found["excluded"], {"grader_not_assessed": 1, "not_comparable": 1})
            missing, other = (json.loads(line) for line in trials.getvalue().splitlines())
            self.assertEqual((missing["status"], missing["counted"]), ("not_assessed", False))
            self.assertIn("bundle", missing["reason"])
            self.assertEqual((other["status"], other["counted"]), ("invalid", False))
            self.assertIn("not comparable", other["reason"])


if __name__ == "__main__":
    unittest.main()
