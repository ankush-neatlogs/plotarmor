"""Grades are comparable only if the same rules made them.

tests/fixtures/bench_run_graders_1 is a run that main 8b01b69 made and graded with bench-graders/1.
Grading its ledgers with the rules of today gives other checks, reasons and counts. Nothing may
show that as a difference of the trial, or hide it: a replay, a report and a continued run refuse.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from plotarmor.bench import bundle, command, replay, report
from plotarmor.bench.graders import RULES_VERSION, grade
from plotarmor.bench.registry import ROOT
from plotarmor.bench.runner import settle

OLD = Path(__file__).parent / "fixtures" / "bench_run_graders_1"


def one_scenario(root: Path) -> list[str]:
    """The arguments for a run of the scenario of the stored run, and nothing else."""
    scenarios = root / "scenarios"
    scenarios.mkdir()
    shutil.copytree(ROOT / "refund-timeout-after-write", scenarios / "refund-timeout-after-write")
    (scenarios / "suites.json").write_text(json.dumps({"one": ["refund-timeout-after-write@1"]}), encoding="utf-8")
    return ["--suite", "one", "--agents", "retries-new-key", "--repeats", "1", "--scenarios", str(scenarios)]


def bench(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = command.main(list(args))
    return code, out.getvalue(), err.getvalue()


class OldRun(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run_dir = Path(directory.name) / "run"
        shutil.copytree(OLD, self.run_dir)
        self.bundles = sorted(path.parent for path in self.run_dir.glob("trials/**/grades.json"))

    def test_the_stored_run_is_whole_and_was_graded_by_the_first_rules(self) -> None:
        self.assertEqual(RULES_VERSION, "bench-graders/2")
        self.assertEqual(len(self.bundles), 2)
        self.assertEqual(json.loads((self.run_dir / "manifest.json").read_text())["rules_version"], "bench-graders/1")
        for directory in self.bundles:
            stored = bundle.read(directory)  # complete: every file has the hash that its manifest names
            self.assertEqual((stored.grades["rules_version"], replay.rules_of(directory)), ("bench-graders/1", "bench-graders/1"))

    def test_the_rules_of_today_grade_its_ledgers_differently(self) -> None:
        # This is why it cannot be compared: the difference is one of the rules, not of the trial.
        for directory in self.bundles:
            stored = bundle.read(directory)
            again = settle(grade(stored.scenario, stored.ledger).to_dict(), stored.manifest["subject"], stored.unfired)
            self.assertEqual(again["rules_version"], RULES_VERSION)
            self.assertNotEqual(sorted(check["rule"] for check in again["checks"]), sorted(check["rule"] for check in stored.grades["checks"]))
            self.assertNotEqual(set(again["measures"]), set(stored.grades["measures"]))

    def test_a_replay_says_that_other_rules_graded_it_and_compares_nothing(self) -> None:
        for directory in self.bundles:
            for again in (replay.regrade, replay.rerun):
                with self.subTest(directory=directory.name, how=again.__name__), self.assertRaises(replay.OtherRules) as refused:
                    again(directory)
                text = str(refused.exception)
                self.assertIn("graded by the rules bench-graders/1, and these are bench-graders/2", text)
                self.assertIn("nothing was compared", text)

    def test_the_command_counts_no_such_trial_as_the_same_and_does_not_end_well(self) -> None:
        for target, trials in ((self.run_dir, 2), (self.bundles[0], 1)):
            for more in ((), ("--rerun",)):
                with self.subTest(target=target.name, more=more):
                    code, text, _ = bench("replay", str(target), *more)
                    self.assertEqual(code, 1)
                    self.assertEqual(text.count("NOT COMPARED"), trials)
                    self.assertNotIn("DIFFERENT", text)
                    self.assertIn("0 trials graded", text)
                    self.assertIn("0 with the same result, 0 different.", text)
                    self.assertIn(f"{trials} trials were not compared: other rules graded them than bench-graders/2.", text)

    def test_a_report_of_today_is_not_built_from_its_records(self) -> None:
        with self.assertRaises(bundle.BundleError) as refused:
            report.build(self.run_dir)
        self.assertIn("graded by the rules bench-graders/1, and these are bench-graders/2", str(refused.exception))
        code, _, errors = bench("report", str(self.run_dir))
        self.assertNotEqual(code, 0)
        self.assertIn("its report is not built again", errors)
        self.assertEqual(sorted(path.name for path in self.run_dir.iterdir()), ["README.md", "environment.json", "manifest.json", "runs.jsonl", "trials"])

    def test_it_cannot_be_continued_with_the_rules_of_today(self) -> None:
        before = sorted(path.relative_to(self.run_dir).as_posix() for path in self.run_dir.rglob("*"))
        code, _, errors = bench(*one_scenario(self.run_dir.parent), "--subjects", "raw,guard,full", "--continue", str(self.run_dir))
        self.assertNotEqual(code, 0)
        self.assertIn("graded by the rules bench-graders/1, and these are bench-graders/2", errors)
        self.assertIn("Start a new run with --out", errors)
        self.assertEqual(sorted(path.relative_to(self.run_dir).as_posix() for path in self.run_dir.rglob("*")), before)

    def test_grades_that_do_not_name_their_rules_are_not_compared_either(self) -> None:
        directory = self.bundles[0]
        self.assertIsNone(replay.rules_of(directory / "missing"))
        with self.assertRaises(replay.OtherRules) as refused:
            replay.comparable(directory / "missing")
        self.assertIn("of an unknown version", str(refused.exception))


class RunOfToday(unittest.TestCase):
    def test_a_run_of_today_is_graded_by_version_2_and_replays_the_same(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "run"
            code, _, errors = bench(*one_scenario(Path(directory)), "--subjects", "raw,guard", "--out", str(out))
            self.assertIn(code, (0, 1), errors)  # 1 is the verdict of the gates: without PlotArmor the refund is made twice
            self.assertEqual(json.loads((out / "manifest.json").read_text())["rules_version"], RULES_VERSION)
            for grades in out.glob("trials/**/grades.json"):
                self.assertEqual(replay.rules_of(grades.parent), RULES_VERSION)
                self.assertEqual(replay.regrade(grades.parent), [])
            code, text, _ = bench("replay", str(out), "--rerun")
            self.assertEqual(code, 0, text)
            self.assertIn("2 trials graded and run again without a model call: 2 with the same result, 0 different.", text)
            self.assertNotIn("NOT COMPARED", text)


if __name__ == "__main__":
    unittest.main()
