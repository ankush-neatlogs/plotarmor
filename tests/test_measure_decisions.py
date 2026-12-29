"""Asking about the stored runs of a benchmark, and scoring them again, on runs that this test makes itself."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from measurements.decisions import __main__ as decisions
from plotarmor.bench import runner
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.registry import ROOT as SCENARIOS
from plotarmor.bench.registry import Registry
from plotarmor.decision import DecisionFailed
from plotarmor.schema import Subject


class DecisionMeasurementTest(unittest.TestCase):
    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.run_, self.out = Path(home.name) / "run", Path(home.name) / "answers"
        bench = self.run_ / "bench"
        bench.mkdir(parents=True)
        entry = Registry(SCENARIOS).suite("first")[1]
        habit = "retries-new-key"
        agent = runner.AgentSpec(
            "scripted", "scripted", "scripted", lambda scenario, home: ScriptedAgent(BY_NAME[habit], scenario), {"habit": habit}
        )
        subjects = (Subject.RAW, Subject.OBSERVE, Subject.FULL)
        plan = runner.Plan("first", (entry,), (agent,), subjects, repeats=1, prices=SCRIPTED_PRICES, jobs=1)
        records = runner.run(plan, bench, grade)
        (bench / "runs.jsonl").write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        (self.run_ / "run.json").write_text(json.dumps({"trials_planned": len(records), "stopped": None, "rehearsal": None, "parts_that_were_killed": 0, "model": "scripted"}), encoding="utf-8")

    def test_store_and_page_use_stored_answers_without_model_calls(self) -> None:
        decisions.ask(self.run_, self.out, decisions.Rehearsed(), "evening-2", 2)
        with tempfile.TemporaryDirectory() as output:
            folder = Path(output)
            with mock.patch.object(decisions, "RESULTS_DIR", folder / "results"), mock.patch.object(decisions, "PAGE", folder / "verdict-numbers.md"):
                stored = decisions.store(self.run_, self.out, "evening-2", "scripted-evening-2", "development")
                self.assertEqual(stored["requests"]["not_asked"], 0)
                self.assertTrue((folder / "results/scripted-evening-2.json").is_file())
                self.assertTrue(decisions.write_page())
                self.assertTrue(decisions.write_page(check=True))
                page = (folder / "verdict-numbers.md").read_text(encoding="utf-8")
                self.assertIn("The grader is the benchmark's independent rule set", page)
                self.assertIn("| full | owner's list | rules |", page)

    def test_store_refuses_an_incomplete_run(self) -> None:
        (self.run_ / "run.json").write_text(json.dumps({"trials_planned": 4, "stopped": None}), encoding="utf-8")
        with tempfile.TemporaryDirectory() as output, self.assertRaisesRegex(ValueError, "incomplete"):
            with mock.patch.object(decisions, "RESULTS_DIR", Path(output)):
                decisions.store(self.run_, self.out, "evening-2", "bad", "development")

    def test_every_run_is_asked_twice_and_found_again(self) -> None:
        client = decisions.Rehearsed()
        done = decisions.ask(self.run_, self.out, client, "evening-2", 2)
        self.assertEqual((done["asked"], done["failed"]), (4, 0))  # observe and full, with the owner's list and without
        again = decisions.ask(self.run_, self.out, client, "evening-2", 2)
        self.assertEqual((again["asked"], again["there already"]), (0, 4))
        found = decisions.score(self.run_, self.out)
        self.assertEqual((found["not asked"], found["runs"], found["left out"]), (0, 2, {"setup raw": 1}))
        self.assertEqual(decisions.score(self.run_, self.out, "evening-1")["usd"], 0)  # it was never asked
        self.assertEqual(sum(row[-1] for row in found["counts"]), 12)
        self.assertIn("| full | no list | warn only |", decisions.table(found))

    def test_a_failure_is_kept_out_and_asked_again(self) -> None:
        class Refused(decisions.Rehearsed):
            def decide(self, request):  # type: ignore[no-untyped-def]
                raise DecisionFailed("key", "The decision key is not set.")

        done = decisions.ask(self.run_, self.out, Refused(), "evening-2", 1)
        self.assertEqual((done["asked"], done["failed"]), (0, 4))
        self.assertEqual(decisions.answers(self.out), {})
        self.assertEqual(decisions.score(self.run_, self.out)["not asked"], 4)
        self.assertEqual(json.loads((self.out / "answers.jsonl").read_text().splitlines()[0])["failure"]["code"], "key")


if __name__ == "__main__":
    unittest.main()
