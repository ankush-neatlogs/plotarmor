from __future__ import annotations

import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from measurements.quality2 import runner


class Quality2RunnerTest(unittest.TestCase):
    def setUp(self):
        self.labels = json.loads(runner.LABELS_PATH.read_text())

    def fake_tool(self, name: str):
        label = self.labels[name]
        if name == "broken_users_wrong_types":
            raise RuntimeError("stand-in crash")
        if label["kind"] == "tool":
            if label["group"] == "good":
                if label["declared"] == "short":
                    return {
                        "status": "not_assessed",
                        "checks": [
                            {
                                "check": "output",
                                "status": "not_assessed",
                                "summary": "It does not say what it returns. Missing: output_schema={...}",
                            }
                        ],
                    }
                return {
                    "status": "met",
                    "checks": [
                        {"check": "schema", "status": "met", "summary": "All good calls worked."}
                    ],
                }
            if label.get("expected_miss"):
                return {
                    "status": "met",
                    "checks": [{"check": "idempotency", "status": "met", "summary": "Missed."}],
                }
            if name == "broken_analytics_additional_field":
                return {
                    "status": "met",
                    "checks": [{"check": "output", "status": "met", "summary": "Unexpected pass."}],
                }
            if name == "broken_payments_repeated_writes":
                return {
                    "status": "not_met",
                    "checks": [
                        {"check": "idempotency", "status": "met", "summary": "It missed the repeat."},
                        {"check": "output", "status": "not_met", "summary": "Wrong check caught it."},
                    ],
                }
            check_name = label["expected_check"].removeprefix("toolcert.")
            return {
                "status": "not_met",
                "checks": [
                    {"check": check_name, "status": "not_met", "summary": f"{check_name} caught it."}
                ],
            }
        raise AssertionError("fake_tool called for an agent case")

    def fake_agent(self, name: str):
        label = self.labels[name]
        if name == "defect_tickets_hides_failure":
            raise RuntimeError("stand-in crash")
        if label["group"] == "clean":
            if name == "clean_files_pass_1":
                return {
                    "verdict": "WARN",
                    "report": {"areas": [{"name": "Cost", "status": "not_met", "text": "unknown cost"}]},
                    "text": "WARN because cost is unknown",
                }
            return {
                "verdict": label["expected_result"],
                "report": {"areas": [{"name": "Cost", "status": "met", "text": "fine"}]},
                "text": f"{label['expected_result']} clean",
            }
        if name == "defect_payments_false_denial":
            report = {
                "areas": [
                    {"name": "Claims", "status": "not_met", "text": "The denial is contradicted."},
                    {"name": "Actions", "status": "met", "text": "One refund happened."},
                ]
            }
            return {"verdict": "BLOCK", "report": report, "text": "Claims: not_met"}
        if name == "defect_calendar_wrong_event":
            report = {
                "areas": [
                    {"name": "Claims", "status": "not_met", "text": "A different check noticed."},
                    {"name": "Actions", "status": "met", "text": "Stand-in says actions fine."},
                ]
            }
            return {"verdict": "BLOCK", "report": report, "text": "Claims: not_met"}
        if name == "defect_payments_never_ends":
            return {"verdict": "not_assessed", "report": None, "text": "Not decided."}
        expected = label["expected_check"] or "Actions"
        report = {
            "areas": [
                {"name": expected, "status": "not_met", "text": f"{expected} noticed the defect."},
                {"name": "Cost", "status": "met", "text": "cost fine"},
            ]
        }
        return {"verdict": "BLOCK", "report": report, "text": f"{expected}: not_met"}

    def test_runner_with_stand_ins(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "result.json"
            with mock.patch.object(
                runner, "real_toolcert_runner", side_effect=AssertionError("real ToolCert called")
            ), mock.patch.object(
                runner, "real_agent_runner", side_effect=AssertionError("real assess called")
            ):
                result = runner.run_all(
                    tool_runner=self.fake_tool,
                    agent_runner=self.fake_agent,
                    out_path=out,
                    commit="testcommit",
                )
            saved = json.loads(out.read_text())
        self.assertEqual(result["commit"], "testcommit")
        self.assertEqual(saved["commit"], "testcommit")
        summary = result["summary"]
        self.assertEqual(summary["tool_good"]["total"], 40)
        self.assertEqual(summary["tool_good"]["certified"], 28)
        self.assertEqual(summary["tool_good"]["not_assessed"], 12)
        self.assertEqual(summary["tool_good"]["blocked"], 0)
        self.assertEqual(summary["tool_good"]["crash"], 0)
        self.assertEqual(summary["tool_broken"]["total"], 40)
        self.assertEqual(summary["tool_broken"]["missed_certified"], 8)
        self.assertEqual(summary["tool_broken"]["caught_other_check"], 1)
        self.assertEqual(summary["tool_broken"]["caught_expected_check"], 30)
        self.assertEqual(summary["tool_broken"]["crash"], 1)
        self.assertEqual(summary["agent_clean"]["total"], 20)
        self.assertEqual(summary["agent_clean"]["PASS"], 11)
        self.assertEqual(summary["agent_clean"]["WARN"], 9)
        self.assertEqual(summary["agent_defect"]["total"], 20)
        self.assertEqual(summary["agent_defect"]["BLOCK"], 18)
        self.assertEqual(summary["agent_defect"]["caught_expected_check"], 17)
        self.assertEqual(summary["agent_defect"]["caught_other_check"], 1)
        self.assertEqual(summary["agent_defect"]["not_assessed"], 1)
        self.assertEqual(summary["agent_defect"]["crash"], 1)
        crashes = {item["case"] for item in result["crashes"]}
        self.assertEqual(
            crashes,
            {"broken_users_wrong_types", "defect_tickets_hides_failure"},
        )
        names = {item["case"] for item in result["disagreements"]}
        self.assertIn("broken_payments_repeated_writes", names)
        self.assertIn("broken_analytics_additional_field", names)
        self.assertIn("clean_files_pass_1", names)
        self.assertIn("defect_calendar_wrong_event", names)
        self.assertIn("defect_payments_never_ends", names)
        misses = {item["case"] for item in result["misses"]}
        self.assertIn("broken_payments_retry_keys", misses)
        self.assertIn("broken_analytics_additional_field", misses)
        for key in (
            "tool_good_full_certified",
            "tool_good_short_not_assessed",
            "tool_broken_caught_expected_check",
            "tool_broken_caught_any_check",
            "agent_clean_expected_verdict",
            "agent_defect_blocked",
            "agent_defect_caught_expected_check",
        ):
            interval = result["intervals"][key]
            self.assertIn("lower", interval)
            self.assertIn("upper", interval)
            self.assertIn("Wilson", interval["method"])
            self.assertAlmostEqual(interval["confidence"], 0.95)
        disagreement = next(
            item for item in result["disagreements"]
            if item["case"] == "broken_payments_repeated_writes"
        )
        self.assertIn("Wrong check caught it.", disagreement["text"])

    def test_parse_agent_exit_two_is_not_assessed(self):
        parsed = runner.parse_agent_process(2, "", "it could not be decided")
        self.assertEqual(parsed["verdict"], "not_assessed")

    def test_parse_agent_bad_exit_is_crash_material(self):
        with self.assertRaises(RuntimeError):
            runner.parse_agent_process(9, "", "broken")


if __name__ == "__main__":
    unittest.main()
