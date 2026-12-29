"""CLI-017: compare two commits through the public command."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import cast
from unittest import mock

from plotarmor import cli
from plotarmor.cli import compare, compare_result


class CompareDecisionTest(unittest.TestCase):
    def decide(self, base: dict[str, int], head: dict[str, int], direction: str) -> str:
        thresholds = {
            "head_wrong_at_least": 8,
            "head_right_at_least": 8,
            "base_right_at_most": 2,
        }
        return compare._decide(base, head, 10, direction, thresholds)

    def test_regression_confirms_from_head_wrong_count_and_more_wrong_than_base(self) -> None:
        self.assertEqual(
            self.decide({"right": 10, "wrong": 0, "errors": 0, "other": 0}, {"right": 0, "wrong": 8, "errors": 2, "other": 0}, "regression"),
            "confirmed",
        )

    def test_regression_is_not_reproduced_when_head_is_not_more_wrong(self) -> None:
        self.assertEqual(
            self.decide({"right": 0, "wrong": 8, "errors": 2, "other": 0}, {"right": 0, "wrong": 8, "errors": 2, "other": 0}, "regression"),
            "not_reproduced",
        )

    def test_improvement_confirms_from_head_right_and_base_right_counts(self) -> None:
        self.assertEqual(
            self.decide({"right": 2, "wrong": 8, "errors": 0, "other": 0}, {"right": 8, "wrong": 2, "errors": 0, "other": 0}, "improvement"),
            "confirmed",
        )

    def test_no_change_confirms_when_both_sides_have_enough_right_runs(self) -> None:
        self.assertEqual(
            self.decide({"right": 8, "wrong": 2, "errors": 0, "other": 0}, {"right": 9, "wrong": 1, "errors": 0, "other": 0}, "no_change"),
            "confirmed",
        )

    def test_no_completed_run_is_not_assessed(self) -> None:
        self.assertEqual(
            self.decide({"right": 0, "wrong": 0, "errors": 10, "other": 0}, {"right": 8, "wrong": 2, "errors": 0, "other": 0}, "regression"),
            "not_assessed",
        )

    def test_exactly_twenty_percent_errors_is_allowed(self) -> None:
        self.assertEqual(
            self.decide({"right": 8, "wrong": 0, "errors": 2, "other": 0}, {"right": 0, "wrong": 8, "errors": 2, "other": 0}, "regression"),
            "confirmed",
        )

    def test_more_than_twenty_percent_errors_is_inconclusive(self) -> None:
        self.assertEqual(
            self.decide({"right": 7, "wrong": 0, "errors": 3, "other": 0}, {"right": 0, "wrong": 8, "errors": 2, "other": 0}, "regression"),
            "inconclusive",
        )

    def test_complete_other_runs_do_not_count_as_right(self) -> None:
        self.assertEqual(
            self.decide({"right": 0, "wrong": 0, "errors": 0, "other": 10}, {"right": 0, "wrong": 0, "errors": 0, "other": 10}, "regression"),
            "not_reproduced",
        )


class CompareCliTest(unittest.TestCase):
    def run_cli(self, *arguments: str) -> tuple[int, str, str]:
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = cli.main(arguments)
        return code, output.getvalue(), error.getvalue()

    def record(self, outcome: str = "not_reproduced", direction: str = "no_change") -> dict[str, object]:
        return compare_result.result(
            identifier="agent",
            scenario="refund-compare",
            base="a" * 8,
            head="b" * 8,
            agent="examples/agent.py",
            question="Does it recover?",
            fault="The answer is lost after the write in create_refund.",
            runs_per_side=10,
            criterion="A test rule.",
            base_outcome={"right": 10, "wrong": 0, "errors": 0, "other": 0},
            head_outcome={"right": 10, "wrong": 0, "errors": 0, "other": 0},
            outcome=outcome,
            direction=direction,
            faults=["The answer is lost after the write in create_refund."],
            right_means="one refund",
        )

    def test_prints_reader_fields_and_returns_one_for_regression(self) -> None:
        record = self.record("confirmed", "regression")
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("agent.run_result.json"))) as run:
            code, output, error = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual((code, error), (1, ""))
        self.assertIn("Fault injected:", output)
        self.assertIn("Tool contracts:", output)
        base_outcome = cast(dict[str, object], record["base_outcome"])
        self.assertNotIn("missing", base_outcome)
        run.assert_called_once()

    def test_inconclusive_returns_two(self) -> None:
        record = self.record("inconclusive", "improvement")
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("agent.run_result.json"))):
            code, output, error = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual((code, error), (2, ""))
        self.assertIn("inconclusive", output)

    def test_errors_at_twenty_percent_are_not_inconclusive(self) -> None:
        record = self.record("confirmed", "regression")
        record["base_outcome"] = {"right": 8, "wrong": 0, "errors": 2, "other": 0}
        record["head_outcome"] = {"right": 0, "wrong": 8, "errors": 2, "other": 0}
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("result.json"))):
            code, _, _ = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual(code, 1)

    def test_three_errors_of_ten_are_inconclusive(self) -> None:
        record = self.record("inconclusive", "regression")
        record["base_outcome"] = {"right": 7, "wrong": 0, "errors": 3, "other": 0}
        record["head_outcome"] = {"right": 8, "wrong": 0, "errors": 2, "other": 0}
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("result.json"))):
            code, _, _ = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual(code, 2)

    def test_all_errors_on_one_side_are_not_assessed(self) -> None:
        record = self.record("not_assessed", "regression")
        record["base_outcome"] = {"right": 0, "wrong": 0, "errors": 10, "other": 0}
        record["head_outcome"] = {"right": 8, "wrong": 2, "errors": 0, "other": 0}
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("result.json"))):
            code, _, _ = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual(code, 2)

        with mock.patch("plotarmor.cli.compare.run", side_effect=compare.CompareError("commit bad does not exist")):
            code, output, error = self.run_cli("compare", "agent.py", "--base", "bad", "--head", "b" * 40)
        self.assertEqual((code, output), (2, ""))
        self.assertIn("does not exist", error)

    def test_scenario_rejects_an_absolute_agent_path(self) -> None:
        with self.assertRaisesRegex(compare.CompareError, "relative path"):
            compare._scenario_agent_path("scenario.json", {"agent": "/tmp/other-clone/agent.py"})

    def test_default_wrong_fact_does_not_copy_private_agent_text(self) -> None:
        private = "foo@example.com /Users/someone/key-0123456789abcdef"
        shown = compare._wrong_fact_text({"tool": "send_email", "actual": 2, "expected": 1})
        self.assertNotIn(private, shown)
        self.assertEqual(shown, "send_email was done 2 times, expected 1.")

        with mock.patch("plotarmor.cli.compare.run", side_effect=compare.CompareError("checkout is dirty")):
            code, output, error = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual((code, output), (2, ""))
        self.assertIn("dirty", error)

    def test_ctrl_c_is_exit_two_without_a_traceback(self) -> None:
        with mock.patch("plotarmor.cli.compare.run", side_effect=KeyboardInterrupt):
            code, output, error = self.run_cli("compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual((code, output), (2, ""))
        self.assertIn("stopped", error)
        self.assertNotIn("Traceback", error)

    def test_free_text_scenario_rule_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scenario.json"
            path.write_text(json.dumps({"rule": "head is bad"}), encoding="utf-8")
            code, output, error = self.run_cli("compare", "--scenario", str(path))
        self.assertEqual((code, output), (2, ""))
        self.assertIn("rule must be an object", error)

    def test_threshold_must_fit_the_run_count(self) -> None:
        with self.assertRaises(compare.CompareError):
            compare._validate_thresholds({"head_wrong_at_least": 8}, 5)

    def test_scenario_text_comes_from_file_or_fault(self) -> None:
        given = compare._spec(
            file="agent.py", scenario={"scenario": "A custom comparison.", "fault": {"tool": "create_refund", "kind": "timeout_after_effect"}, "expect": []},
            base="a" * 40, head="b" * 40, fault=None, tool=None, repeats=10, identifier=None,
            direction=None, head_wrong_at_least=None, head_right_at_least=None, base_right_at_most=None,
            scenario_text=None, question=None, right_means=None, other_means=None, finding_id=None, expect=None,
        )
        self.assertEqual(given.scenario, "A custom comparison.")
        fallback = compare._spec(
            file="agent.py", scenario={"fault": {"tool": "create_refund", "kind": "timeout_after_effect"}, "expect": []},
            base="a" * 40, head="b" * 40, fault=None, tool=None, repeats=10, identifier=None,
            direction=None, head_wrong_at_least=None, head_right_at_least=None, base_right_at_most=None,
            scenario_text=None, question=None, right_means=None, other_means=None, finding_id=None, expect=None,
        )
        self.assertEqual(fallback.scenario, "The answer of create_refund is lost after the refund was made")

        with self.assertRaisesRegex(compare.CompareError, "Known fault kinds"):
            compare._spec(
                file="agent.py", scenario={}, base="a" * 40, head="b" * 40, fault="unknown",
                tool="create_refund", repeats=10, identifier=None, direction=None,
                head_wrong_at_least=None, head_right_at_least=None, base_right_at_most=None,
                scenario_text=None, question=None, right_means=None, other_means=None, finding_id=None, expect=None,
            )

    def test_contract_difference_is_plain(self) -> None:
        self.assertIn("Tool contracts differ", compare._contract_note({"create_refund": {"x": 1}}, {"create_refund": {"x": 2}}))


class AgentFileRunnerTest(unittest.TestCase):
    def test_runs_one_file_without_git_checkout_logic(self) -> None:
        result = compare.run_agent_file(
            Path("examples/refund_compare_agent.py"),
            fault="timeout_after_effect",
            repeats=2,
            expect=[{"tool": "create_refund", "times": 1}],
        )
        self.assertEqual(result.counts, {"right": 2, "wrong": 0, "errors": 0, "other": 0})
        self.assertEqual(result.tool, "create_refund")


class CompareWriterTest(unittest.TestCase):
    def test_default_harness_names_real_and_made_up_parts(self) -> None:
        record = compare_result.result(
            identifier="agent", scenario="A comparison.", base="a" * 8, head="b" * 8,
            agent="agent.py", question="Does it work?", fault="A fault.", runs_per_side=1,
            criterion="A rule.", base_outcome={"right": 1, "wrong": 0, "errors": 0, "other": 0},
            head_outcome={"right": 1, "wrong": 0, "errors": 0, "other": 0}, outcome="not_reproduced",
            direction="regression", faults=["A fault."],
        )
        self.assertEqual(
            record["harness"],
            "Real: the code of both commits. Made up: the agent's model, the payment system and the lost answer.",
        )

    def test_result_path_is_relative_inside_current_folder(self) -> None:
        record = {
            "scenario": "A comparison.", "fault": "A fault.",
            "contract_note": "Tool contracts match.",
            "base_outcome": {"right": 1, "wrong": 0, "errors": 0, "other": 0},
            "head_outcome": {"right": 1, "wrong": 0, "errors": 0, "other": 0},
            "outcome": "not_reproduced", "direction": "regression",
        }
        inside = compare_result.text(record, Path.cwd() / "result.json")
        self.assertIn("Result: result.json", inside)
        with tempfile.TemporaryDirectory() as folder:
            outside = compare_result.text(record, Path(folder) / "result.json")
            self.assertIn(f"Result: {Path(folder).resolve() / 'result.json'}", outside)

    def test_writer_keeps_extra_fields_and_refuses_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "agent.run_result.json"
            record = {"id": "agent", "extra": {"evidence": "fake"}}
            compare_result.write(path, record)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), record)
            with self.assertRaises(FileExistsError):
                compare_result.write(path, record)


if __name__ == "__main__":
    unittest.main()
