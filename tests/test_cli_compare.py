"""CLI-017: compare two commits through the public command."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, cast
from unittest import mock

from plotarmor import cli
from plotarmor.cli import compare, compare_result
from plotarmor.schema.jsonschema import mismatches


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

        with self.assertRaisesRegex(compare.CompareError, "Known fault names"):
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


class ReaderScenarioTest(unittest.TestCase):
    ROOT = Path(__file__).parent.parent
    AGENT = ROOT / "examples" / "refund_compare_agent.py"
    BASE = "9cf5fff14201dbb22fb9011428a7664fd56300c3"
    HEAD = "2655cfe37bec398dca31d3b7247e547403991e04"

    def scenario(self, *, base: str, head: str, kind: str, direction: str, rule: dict[str, int]) -> dict[str, object]:
        return {
            "id": f"reader-{direction}",
            "base": base,
            "head": head,
            "agent": None,
            "question": "Does the refund stay single?",
            "fault": {"tool": "create_refund", "kind": kind},
            "expect": [{"tool": "create_refund", "times": 1}],
            "direction": direction,
            "runs_per_side": 1,
            "rule": rule,
            "right_means": "The fake system has one refund.",
            "finding_id": "CLI-018-test",
        }

    def reader_schema(self) -> dict[str, object]:
        return json.loads(
            (self.ROOT / "tests" / "fixtures" / "pull_request_reader" / "run_result.schema.json").read_text(
                encoding="utf-8"
            )
        )

    def assert_reader_result(self, record: dict[str, object]) -> None:
        self.assertEqual(mismatches(self.reader_schema(), record), (), record)

    def run_scenario(self, base: str, head: str, **given: Any) -> dict[str, object]:
        """In a repository of its own: a fresh clone has only the last commit, and may hold changes."""
        with tempfile.TemporaryDirectory() as folder:
            repository, output = Path(folder, "repository"), Path(folder, "output")
            repository.mkdir()
            output.mkdir()

            def git(*arguments: str) -> str:
                who = ("-c", "user.name=test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false")
                done = subprocess.run(["git", *who, *arguments], cwd=repository, check=True, capture_output=True, text=True)
                return done.stdout.strip()

            before = self.AGENT.read_text(encoding="utf-8")
            gives_up = next(line for line in before.splitlines() if line.strip().startswith("return") and "order-100" in line and "answer" not in line)
            again = gives_up[: len(gives_up) - len(gives_up.lstrip())] + 'answer = create_refund("order-100", 2_000, "USD", idempotency_key="again")'
            retries = before.replace(gives_up, again)
            guarded = retries.replace('mode=sys.argv[1] if len(sys.argv) > 1 else "observe"', 'mode="guard"').replace("import sys\n\n", "")
            self.assertEqual(len({before, retries, guarded}), 3)
            git("init", "--quiet")
            commits = {}
            for name, text in (("before", before), ("retries", retries), ("guarded", guarded)):
                (repository / "agent.py").write_text(text, encoding="utf-8")
                git("add", "agent.py")
                git("commit", "--quiet", "-m", name)
                commits[name] = git("rev-parse", "HEAD")
            scenario_path = Path(folder) / "scenario.json"
            scenario = self.scenario(base=commits[base], head=commits[head], **given)
            scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
            record, _ = compare.run(
                str(repository / "agent.py"), scenario=str(scenario_path), output_dir=str(output), identifier=str(scenario["id"])
            )
            return record

    def test_null_agent_uses_the_command_file_and_runs_to_the_end(self) -> None:
        record = self.run_scenario(
            "retries", "guarded", kind="unknown_outcome", direction="improvement", rule={"head_right_at_least": 1, "base_right_at_most": 0}
        )
        self.assertEqual(record["outcome"], "confirmed", record)
        self.assertEqual(record["fault"], "The answer is lost after the write in create_refund.")
        self.assert_reader_result(record)

    def test_both_demo_results_fit_the_reader_schema(self) -> None:
        regression = self.run_scenario(
            "before", "retries", kind="unknown_outcome", direction="regression", rule={"head_wrong_at_least": 1}
        )
        improvement = self.run_scenario(
            "retries", "guarded", kind="unknown_outcome", direction="improvement", rule={"head_right_at_least": 1, "base_right_at_most": 0}
        )
        self.assertEqual((regression["outcome"], improvement["outcome"]), ("confirmed", "confirmed"))
        self.assert_reader_result(regression)
        self.assert_reader_result(improvement)

    def test_inconclusive_and_not_assessed_results_fit_the_reader_schema(self) -> None:
        for outcome, base_outcome, head_outcome in (
            ("inconclusive", {"right": 7, "wrong": 0, "errors": 3, "other": 0}, {"right": 8, "wrong": 0, "errors": 2, "other": 0}),
            ("not_assessed", {"right": 0, "wrong": 0, "errors": 10, "other": 0}, {"right": 8, "wrong": 2, "errors": 0, "other": 0}),
        ):
            record = compare_result.result(
                identifier=f"reader-{outcome}", scenario="A reader test.", base="a" * 8, head="b" * 8,
                agent="examples/refund_compare_agent.py", question="A test?", fault="A fault.", runs_per_side=10,
                criterion="A rule.", base_outcome=base_outcome, head_outcome=head_outcome, outcome=outcome,
                direction="regression", faults=["A fault."], right_means="one refund",
            )
            self.assert_reader_result(record)

    def test_each_reader_fault_name_maps_to_the_real_fault(self) -> None:
        expected = {
            "timeout": "timeout_before_effect",
            "unknown_outcome": "timeout_after_effect",
            "rate_limit": "rate_limit",
            "partial_result": "malformed_json",
            "delivered_twice": "duplicate_delivery",
            "server_error": "disconnect_before_effect",
        }
        for name, actual in expected.items():
            with self.subTest(name):
                self.assertEqual(compare._normalize_fault(name), actual)
                self.assertEqual(compare._spec(
                    file=str(self.AGENT), scenario={"fault": {"tool": "create_refund", "kind": name}, "expect": []},
                    base=self.BASE, head=self.HEAD, fault=None, tool=None, repeats=1, identifier="x",
                    direction="regression", head_wrong_at_least=1, head_right_at_least=None, base_right_at_most=None,
                    scenario_text=None, question=None, right_means=None, other_means=None, finding_id=None, expect=None,
                ).fault_kind, actual)
                with mock.patch.object(
                    compare,
                    "_invoke_agent_file",
                    return_value=compare.AgentRunResult(
                        "create_refund", {}, (), {"right": 0, "wrong": 0, "errors": 0, "other": 0}, (), ()
                    ),
                ) as invoke:
                    compare.run_agent_file(self.AGENT, fault=name, repeats=1)
                    self.assertEqual(invoke.call_args.args[1], actual)

    def test_compare_scenario_schema_accepts_null_or_missing_agent(self) -> None:
        schema = json.loads((self.ROOT / "schemas" / "compare-scenario.schema.json").read_text(encoding="utf-8"))
        given = self.scenario(base=self.BASE, head=self.HEAD, kind="timeout", direction="regression", rule={"head_wrong_at_least": 1})
        self.assertEqual(mismatches(schema, given), ())
        omitted = dict(given)
        omitted.pop("agent")
        self.assertEqual(mismatches(schema, omitted), ())

        with self.assertRaisesRegex(compare.CompareError, "timeout.*unknown_outcome.*server_error"):
            compare._normalize_fault("not-a-reader-fault")

    def test_null_agent_without_command_file_is_clear(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            scenario = Path(folder) / "scenario.json"
            scenario.write_text(json.dumps(self.scenario(base=self.BASE, head=self.HEAD, kind="timeout", direction="regression", rule={"head_wrong_at_least": 1})), encoding="utf-8")
            with self.assertRaisesRegex(compare.CompareError, "Give FILE on the command line"):
                compare.run(None, scenario=str(scenario), output_dir=folder)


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
