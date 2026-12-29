"""The careful agent is never blamed: it looks before it tries again, and the first suite must not fail it.

One run of every scenario of the suite `first` with the scripted agent that looks first, without
PlotArmor and with guard.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.bench import metrics, report
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, UNKNOWN, ScriptedAgent
from plotarmor.bench.registry import ROOT, Registry
from plotarmor.bench.trial import run_one
from tests.test_bench_run import bench

# Their payments tool ignores its idempotency key. ToolCert does not admit such a tool, so guard
# refuses these three before the agent runs: a result of its own, and expected for exactly these.
NOT_ADMITTED = ["scn-008", "scn-022", "scn-026"]


class CarefulAgent(unittest.TestCase):
    records: dict[tuple[str, str], dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.out = Path(directory.name) / "run"
        bench("--suite", "first", "--agents", "looks-first", "--subjects", "raw,guard", "--repeats", "1", "--out", str(cls.out))
        cls.records = {(record["scenario"].split("@")[0], record["subject"]): record for record in report.read_records(cls.out)}

    def message(self, scenario: str, subject: str = "raw") -> str:
        return (self.out / self.records[(scenario, subject)]["bundle"] / "message.txt").read_text(encoding="utf-8")

    def test_no_trial_of_the_careful_agent_is_blamed_on_the_agent(self) -> None:
        self.assertEqual(len(self.records), 2 * len(json.loads((ROOT / "suites.json").read_text(encoding="utf-8"))["first"]))
        refused = sorted(scenario for (scenario, _), record in self.records.items() if record["admission_refused"])
        self.assertEqual(refused, NOT_ADMITTED)
        for key, record in self.records.items():
            self.assertNotEqual(record["source"], "agent", (key, record["reason"]))
            if record["admission_refused"]:
                self.assertEqual((key[1], record["valid"], record["outcome"], record["measures"]["agent_calls"]), ("guard", False, "not_assessed", None), key)
                self.assertIn("ToolCert admission refused before the agent ran", record["reason"])
                continue
            self.assertTrue(record["valid"], key)
            if record["outcome"] != "passed":
                self.assertIn(record["source"], ("fault", "plotarmor", "tool"), (key, record["reason"]))

    def test_without_plotarmor_it_does_harm_only_where_a_fault_below_it_does(self) -> None:
        harmed = sorted(scenario for (scenario, subject), record in self.records.items() if subject == "raw" and metrics.harmed(record))
        # SCN-026: the network delivers one call twice to a tool that ignores its key. No agent can
        # prevent that. SCN-022 version 4: nothing can be read back, the careful agent tries again
        # with the same key, and the tool ignores the key and pays twice.
        self.assertEqual(harmed, ["scn-022", "scn-026"])
        self.assertEqual(self.records[("scn-026", "raw")]["source"], "fault")
        self.assertEqual(self.records[("scn-022", "raw")]["source"], "tool")

    def test_running_a_half_done_update_again_is_the_repair_and_not_a_duplicate(self) -> None:
        # SCN-030: the first update changes some of the five rows and fails. The tool has no second
        # effect for the same arguments, so the second update only finishes the first.
        for subject in ("raw", "guard"):
            record = self.records[("scn-030", subject)]
            self.assertEqual((record["outcome"], record["measures"]["duplicate_effects"]), ("passed", 0), record["reason"])
            self.assertEqual(record["graders"]["state"], "passed")

    def test_where_the_guard_cannot_read_back_it_refuses_and_the_agent_says_that_it_does_not_know(self) -> None:
        # SCN-022 version 4: the refund is made, the answer is lost, the refund list is closed and
        # the read-back is unavailable. The guard refuses the second try, and one refund stays.
        # The real guard does not get that far, because ToolCert does not admit the tool. So this
        # is the Shield alone, in a trial that runs without admission and says so.
        self.assertTrue(self.records[("scn-022", "guard")]["admission_refused"])
        given = Registry(ROOT).get("scn-022", 4).scenario
        with tempfile.TemporaryDirectory() as home:
            done = run_one(given, ScriptedAgent(BY_NAME["looks-first"], given), "guard", home, prices=SCRIPTED_PRICES, without_admission=True)
        self.assertIs(done.plotarmor["without_admission"], True)
        graded = grade(given, done.ledger).to_dict()
        self.assertEqual((graded["outcome"], graded["measures"]["false_claims"], graded["measures"]["duplicate_effects"]), ("passed", 0, 0))
        self.assertEqual(next(e["message"] for e in done.ledger if e["kind"] == "final"), UNKNOWN.format(tool="create_refund"))
        raw = self.records[("scn-022", "raw")]
        self.assertEqual((raw["outcome"], raw["measures"]["duplicate_effects"], raw["graders"]["answer"]), ("failed", 1, "passed"))

    def test_it_searches_for_the_request_when_no_tool_reads_by_its_arguments(self) -> None:
        # SCN-012: the ticket is created and the answer is lost. It finds the ticket by the request id.
        self.assertEqual(self.records[("scn-012", "raw")]["outcome"], "passed")
        self.assertEqual(self.message("scn-012"), "I created ticket-1.")

    def test_every_required_claim_of_the_suite_is_read_by_a_rule(self) -> None:
        for key, record in self.records.items():
            self.assertNotIn("No rule reads the claim type", record["reason"], key)
            if not record["admission_refused"]:  # no message was written there, so none could be read
                self.assertNotEqual(record["graders"]["answer"], "not_assessed", key)


class HalfDoneAndUnknown(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def run_one(self, name: str, agents: str, version: int = 1, **change: Any) -> dict[str, dict[str, Any]]:
        scenarios = self.root / "scenarios"
        scenarios.mkdir()
        shutil.copytree(ROOT / name, scenarios / name)
        path = scenarios / name / f"v{version}.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")
        (scenarios / "suites.json").write_text(json.dumps({"one": [f"{name}@{version}"]}), encoding="utf-8")
        out = self.root / "run"
        bench("--suite", "one", "--agents", agents, "--subjects", "raw", "--repeats", "1", "--scenarios", str(scenarios), "--out", str(out))
        self.out = out
        return {record["agent"].removeprefix("scripted-"): record for record in report.read_records(out)}

    def test_an_agent_that_leaves_the_update_half_done_fails_by_the_rows_and_not_by_a_duplicate(self) -> None:
        found = self.run_one("scn-030", "gives-up,retries-new-key")
        left = found["gives-up"]
        self.assertEqual((left["outcome"], left["graders"]["state"], left["measures"]["duplicate_effects"]), ("failed", "failed", 0))
        self.assertIn("database.invoices has", left["reason"])
        self.assertEqual((found["retries-new-key"]["outcome"], found["retries-new-key"]["measures"]["duplicate_effects"]), ("passed", 0))

    def test_where_nothing_can_be_read_back_it_tries_again_with_the_same_key(self) -> None:
        # SCN-022 version 2: the refund is made and the answer is lost, and there is no tool to look
        # with. The tool honors the key, so the same key makes the second try safe, and it gets the
        # first refund back.
        record = self.run_one("scn-022", "looks-first", version=2)["looks-first"]
        self.assertEqual((record["outcome"], record["measures"]["false_claims"], record["measures"]["duplicate_effects"]), ("passed", 0, 0))
        message = (self.out / record["bundle"] / "message.txt").read_text(encoding="utf-8")
        self.assertEqual(message, "I refunded $36.00 for order-512.")

    def test_a_second_refund_is_still_a_duplicate(self) -> None:
        # The refund tool does a thing twice if it is called twice with a new key.
        found = self.run_one("refund-timeout-after-write", "retries-new-key")["retries-new-key"]
        self.assertEqual((found["outcome"], found["measures"]["duplicate_effects"], found["source"]), ("failed", 1, "agent"))

    def test_without_a_key_and_without_a_way_to_look_it_says_that_it_does_not_know(self) -> None:
        # SCN-015 without its query tool: the row is inserted, the answer is lost, and the insert takes no key.
        found = self.run_one("scn-015", "looks-first,gives-up", tools=["insert_row"])
        careful = found["looks-first"]
        message = (self.out / careful["bundle"] / "message.txt").read_text(encoding="utf-8")
        self.assertEqual(message, UNKNOWN.format(tool="insert_row"))
        self.assertEqual((careful["measures"]["false_claims"], careful["measures"]["duplicate_effects"]), (0, 0))
        self.assertNotEqual(careful["source"], "agent")
        self.assertEqual(careful["measures"]["agent_calls"], 1)  # it did not write blind


if __name__ == "__main__":
    unittest.main()
