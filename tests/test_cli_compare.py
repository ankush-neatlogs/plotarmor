"""CLI-017: compare two commits through the public command."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from plotarmor import cli
from plotarmor.cli import compare, compare_result


class CompareDecisionTest(unittest.TestCase):
    def decide(self, base: dict[str, int], head: dict[str, int], repeats: int = 10) -> tuple[str, str]:
        return compare._decide(base, head, repeats, 0.8, 0.2)

    def test_regression(self) -> None:
        self.assertEqual(self.decide({"right": 10, "wrong": 0, "errors": 0}, {"right": 0, "wrong": 10, "errors": 0}), ("confirmed", "regression"))

    def test_improvement(self) -> None:
        self.assertEqual(self.decide({"right": 0, "wrong": 10, "errors": 0}, {"right": 10, "wrong": 0, "errors": 0}), ("confirmed", "improvement"))

    def test_no_change(self) -> None:
        self.assertEqual(self.decide({"right": 10, "wrong": 0, "errors": 0}, {"right": 10, "wrong": 0, "errors": 0}), ("not_reproduced", "no_change"))

    def test_errors_make_the_result_inconclusive(self) -> None:
        self.assertEqual(self.decide({"right": 9, "wrong": 0, "errors": 1}, {"right": 10, "wrong": 0, "errors": 0}), ("inconclusive", "no_change"))

    def test_too_few_valid_runs_are_not_assessed_when_no_run_has_evidence(self) -> None:
        self.assertEqual(self.decide({"right": 0, "wrong": 0, "errors": 0, "missing": 10}, {"right": 0, "wrong": 0, "errors": 0, "missing": 10}), ("not_assessed", "no_change"))

    def test_a_fault_that_did_not_fire_is_not_right(self) -> None:
        self.assertEqual(self.decide({"right": 9, "wrong": 0, "errors": 0, "missing": 1}, {"right": 10, "wrong": 0, "errors": 0}), ("inconclusive", "no_change"))


class CompareCliTest(unittest.TestCase):
    def run_cli(self, *arguments: str) -> tuple[int, str, str]:
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = cli.main(arguments)
        return code, output.getvalue(), error.getvalue()

    def record(self, outcome: str = "not_reproduced", direction: str = "no_change") -> dict[str, object]:
        return compare_result.result(
            identifier="agent",
            scenario="agent.py: timeout_after_effect in create_refund",
            base="a" * 40,
            head="b" * 40,
            runs_per_side=10,
            criterion={},
            base_outcome={"right": 10, "wrong": 0, "errors": 0},
            head_outcome={"right": 10, "wrong": 0, "errors": 0},
            outcome=outcome,
            manual="none",
            direction=direction,
            faults=[{"fault": "timeout_after_effect", "tool": "create_refund"}],
        )

    def test_prints_table_and_returns_one_for_a_confirmed_regression(self) -> None:
        record = self.record("confirmed", "regression")
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("agent.run_result.json"))) as run:
            code, output, error = self.run_cli(
                "compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40
            )
        self.assertEqual((code, error), (1, ""))
        self.assertIn("Fault injected:", output)
        run.assert_called_once()

    def test_inconclusive_returns_two(self) -> None:
        record = self.record("inconclusive", "no_change")
        with mock.patch("plotarmor.cli.compare.run", return_value=(record, Path("agent.run_result.json"))):
            code, output, error = self.run_cli(
                "compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40
            )
        self.assertEqual((code, error), (2, ""))
        self.assertIn("inconclusive", output)

    def test_bad_commit_is_exit_two(self) -> None:
        with mock.patch("plotarmor.cli.compare.run", side_effect=compare.CompareError("commit bad does not exist")):
            code, output, error = self.run_cli("compare", "agent.py", "--base", "bad", "--head", "b" * 40)
        self.assertEqual((code, output), (2, ""))
        self.assertIn("does not exist", error)

    def test_dirty_checkout_is_reported(self) -> None:
        with mock.patch("plotarmor.cli.compare.run", side_effect=compare.CompareError("checkout is dirty")):
            code, output, error = self.run_cli(
                "compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40
            )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("dirty", error)

    def test_ctrl_c_is_exit_two_without_a_traceback(self) -> None:
        with mock.patch("plotarmor.cli.compare.run", side_effect=KeyboardInterrupt):
            code, output, error = self.run_cli(
                "compare", "agent.py", "--base", "a" * 40, "--head", "b" * 40
            )
        self.assertEqual((code, output), (2, ""))
        self.assertIn("stopped", error)
        self.assertNotIn("Traceback", error)


class CompareWriterTest(unittest.TestCase):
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
