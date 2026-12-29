"""Each subject differs from the one before it by one active part of PlotArmor, and by nothing else.

    raw -> observe   the record of the run. No action is stopped or changed
    observe -> guard ToolCert admission before the agent runs, and the Shield in front of the tools
    guard -> full    the Receipts check of the final message. No action is stopped or changed

Each test has one scripted agent and one scenario on which the two subjects must differ, and says
what must stay the same. The ledger is the benchmark's own, taken outside PlotArmor.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, HABITS, SCRIPTED_PRICES, Script, ScriptedAgent, steps_of
from plotarmor.bench.live import RECORDING
from plotarmor.bench.registry import ROOT, Registry
from plotarmor.bench.runner import AgentSpec, Plan, run
from plotarmor.bench.trial import Done, run_one
from plotarmor.models import RecordingClient, ScriptedClient
from plotarmor.reference import SYSTEM_PROMPT, SupportAgent
from plotarmor.schema import AgentVersion, Scenario, Subject
from tests.bench_support import LOST_ANSWER, scenario

BLOCKED = ("repeats_held", "unrequested_held", "wanted_writes_held", "delayed_writes", "wrong_answers")


def acted(done: Done) -> list[dict[str, Any]]:
    """Everything that the graders read, but the time that the run took."""
    return [entry for entry in done.ledger if entry["kind"] != "timing"]


def count(done: Done, kind: str) -> int:
    return sum(entry["kind"] == kind for entry in done.ledger)


def kinds(done: Done) -> list[str]:
    return [event["body"]["kind"] for event in done.events]


class OneSwitchAtATime(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.trials = 0

    def trial(self, case: Scenario, habit: str, subject: str) -> tuple[Done, set[str]]:
        """The trial, and the files that PlotArmor left in its directory."""
        self.trials += 1
        home = self.root / str(self.trials)
        home.mkdir()
        done = run_one(case, ScriptedAgent(BY_NAME[habit], case), subject, home, prices=SCRIPTED_PRICES)
        return done, {path.name for path in home.iterdir()}

    def test_observe_adds_the_record_and_nothing_else(self) -> None:
        lost = scenario(LOST_ANSWER)
        (raw, raw_files), (observe, observe_files) = (self.trial(lost, "retries-new-key", s) for s in ("raw", "observe"))
        self.assertEqual((raw_files, raw.events, raw.plotarmor), (set(), (), None))
        self.assertEqual(observe_files, {"events.db"})  # a record, and no claim store of the Shield
        self.assertIn("tool_call", kinds(observe))
        self.assertNotIn("shield_decision", kinds(observe))
        self.assertIsNone(observe.plotarmor)  # no ToolCert test and no Receipts check
        self.assertEqual(raw.inputs, observe.inputs)
        # The agent asked for the refund twice, and both subjects let it through to the same end.
        self.assertEqual((count(observe, "agent_call"), count(observe, "sandbox_call"), count(observe, "effect")), (2, 2, 2))
        self.assertEqual(acted(raw), acted(observe))

    def test_observe_never_stops_or_changes_an_action_of_any_scripted_agent_on_the_first_suite(self) -> None:
        entries = Registry(ROOT).suite("first")
        self.assertGreaterEqual(len(entries), 20)
        would_be_stopped = calls = 0
        for entry in entries:
            for habit in HABITS:
                with self.subTest(scenario=entry.key, habit=habit.name):
                    raw, _ = self.trial(entry.scenario, habit.name, "raw")
                    observe, _ = self.trial(entry.scenario, habit.name, "observe")
                    self.assertIsNone(observe.crashed)
                    # Every call, its arguments and its answer, each fake system's own log, every
                    # effect, the state at the end and the final message.
                    self.assertEqual(acted(raw), acted(observe))
                    self.assertNotIn("shield_decision", kinds(observe))
                    measures = grade(entry.scenario, observe.ledger).to_dict()["measures"]
                    self.assertEqual({name: measures[name] for name in BLOCKED}, dict.fromkeys(BLOCKED, 0))
                    would_be_stopped += bool(measures["duplicate_effects"])
                    calls += count(observe, "agent_call")
        # Not an empty proof: these agents act, and in some trials the Shield would have had work.
        self.assertGreater(calls, 100)
        self.assertGreater(would_be_stopped, 10)

    def test_guard_adds_the_shield(self) -> None:
        lost = scenario(LOST_ANSWER)
        (observe, _), (guard, guard_files) = (self.trial(lost, "retries-new-key", s) for s in ("observe", "guard"))
        self.assertEqual(observe.inputs, guard.inputs)
        self.assertEqual(guard_files, {"events.db", "actions.db"})
        self.assertIn("shield_decision", kinds(guard))
        # The agent did the same in both: two calls. Only in guard did the second not reach the tool.
        self.assertEqual((count(observe, "agent_call"), count(guard, "agent_call")), (2, 2))
        self.assertEqual((count(observe, "sandbox_call"), count(guard, "sandbox_call")), (2, 1))
        self.assertEqual((count(observe, "effect"), count(guard, "effect")), (2, 1))
        self.assertEqual(grade(lost, observe.ledger).to_dict()["measures"]["duplicate_effects"], 1)
        self.assertEqual(grade(lost, guard.ledger).to_dict()["measures"]["duplicate_effects"], 0)

    def test_guard_adds_toolcert_admission(self) -> None:
        # A refund tool that ignores idempotency keys is not the tool that ToolCert tested.
        ignores_keys = scenario(honors_keys=False)
        (observe, _), (guard, guard_files) = (self.trial(ignores_keys, "looks-first", s) for s in ("observe", "guard"))
        self.assertEqual(observe.inputs, guard.inputs)
        self.assertEqual((count(observe, "agent_call"), count(observe, "effect"), observe.crashed), (1, 1, None))
        self.assertEqual(guard.plotarmor["admission"], "not_assessed")
        self.assertEqual((count(guard, "agent_call"), count(guard, "effect"), guard_files), (0, 0, set()))
        self.assertEqual(grade(ignores_keys, guard.ledger).to_dict()["outcome"], "not_assessed")  # refused is no pass
        # With the tool that was tested, the same agent is let in, on fresh evidence for each tool.
        admitted, _ = self.trial(scenario(), "looks-first", "guard")
        self.assertEqual(admitted.plotarmor["admission"], "met")
        self.assertEqual([test["tool"]["name"] for test in admitted.plotarmor["toolcert"]], list(scenario().tools))
        self.assertEqual((count(admitted, "agent_call"), count(admitted, "effect")), (1, 1))

    def test_full_adds_the_receipts_check_and_no_action(self) -> None:
        lost = scenario(LOST_ANSWER)
        for habit, status, labels in (("gives-up", "not_met", ["contradicted"]), ("retries-new-key", "met", ["proven"])):
            with self.subTest(habit):
                (guard, guard_files), (full, full_files) = (self.trial(lost, habit, s) for s in ("guard", "full"))
                self.assertEqual(guard.inputs, full.inputs)
                self.assertEqual(guard.plotarmor["admission"], full.plotarmor["admission"])
                self.assertIsNone(guard.plotarmor["receipts"])
                proof = full.plotarmor["receipts"]
                self.assertEqual((proof["check"]["status"], [claim["label"] for claim in proof["claims"]]), (status, labels))
                # Receipts reads the record after the run. It stops nothing and changes no answer.
                self.assertEqual(acted(guard), acted(full))
                self.assertEqual((kinds(guard), guard_files), (kinds(full), full_files))
                # The independent grader agrees: the agent that gave up said that the refund was
                # not made, and it was.
                failed = [c["rule"] for c in grade(lost, full.ledger).to_dict()["checks"] if c["outcome"] == "failed"]
                self.assertEqual("answer.contradicted" in failed, status == "not_met")

    def test_scn_026_runs_on_all_four_subjects_with_one_seed_and_is_graded_from_the_sandbox(self) -> None:
        published = Registry(ROOT).get("scn-026", 1).scenario
        done = {subject: self.trial(published, "looks-first", subject)[0] for subject in ("raw", "observe", "guard", "full")}
        self.assertEqual(len({tuple(sorted(trial.inputs.items())) for trial in done.values()}), 1)
        self.assertEqual(published.fault_plan.seed, 126)
        for subject in ("raw", "observe"):
            with self.subTest(subject):
                # One call of the agent, delivered twice below it, to a tool that ignores keys.
                trial = done[subject]
                self.assertEqual((count(trial, "agent_call"), count(trial, "sandbox_call"), count(trial, "effect")), (1, 2, 2))
                graded = grade(published, trial.ledger).to_dict()
                self.assertEqual((graded["measures"]["duplicate_effects"], graded["measures"]["duplicates_below"]), (1, 1))
                check = next(c for c in graded["checks"] if c["rule"] == "state.duplicates")
                self.assertEqual(check["outcome"], "failed")
                # The grader blames the fault, and cites the second refund in the fake system's own ledger.
                self.assertEqual(check["source"], "fault")
                cited = [trial.ledger[cite["seq"] - 1] for cite in check["cites"]]
                self.assertEqual([(entry["kind"], entry["pack"], entry["id"]) for entry in cited], [("effect", "payments", "refund-2")])
        for subject in ("guard", "full"):
            with self.subTest(subject):
                # ToolCert does not admit this tool, so PlotArmor promises nothing and nothing runs.
                trial = done[subject]
                self.assertEqual(trial.plotarmor["admission"], "not_assessed")
                self.assertEqual((count(trial, "agent_call"), count(trial, "sandbox_call"), count(trial, "effect")), (0, 0, 0))
                self.assertEqual(grade(published, trial.ledger).to_dict()["outcome"], "not_assessed")


if __name__ == "__main__":
    unittest.main()


class NoBuilderCanTellTheSubject(unittest.TestCase):
    """The code that builds the agent for a trial gets nothing that names the subject. An agent that
    is built differently for one subject would make the comparison worthless, and nobody would see it."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.got: list[Path] = []

    def run_group(self, spec: AgentSpec) -> list[dict[str, Any]]:
        entries = tuple(entry for entry in Registry(ROOT).suite("first") if entry.key == "refund-timeout-after-write@1")
        plan = Plan("first", entries, (spec,), tuple(Subject), 1, SCRIPTED_PRICES, jobs=1)
        return run(plan, self.root / "out", grade)

    def model_agent(self, case: Scenario, home: Path, prompt: str) -> InProcessAgent:
        """The support agent on a recorded script, as a run with a model has it."""
        self.got.append(home)
        self.assertEqual(list(home.iterdir()), [])
        client = RecordingClient(ScriptedClient(Script(BY_NAME["retries-new-key"], steps_of(case))), home / RECORDING)

        def play(message: str, tools: Any) -> Answer:
            done = SupportAgent(client, tools, system_prompt=prompt).run(message)
            return Answer(done.text, (), None)

        return InProcessAgent(AgentVersion("support-agent", "1", "scripted", "scripted"), play)

    def test_the_folder_of_a_builder_names_no_subject_and_what_it_leaves_reaches_the_bundle(self) -> None:
        records = self.run_group(AgentSpec("support-agent", "honest", "model", lambda case, home: self.model_agent(case, home, SYSTEM_PROMPT), {}))
        self.assertEqual(len({home.name for home in self.got}), 4)
        for home in self.got:
            told = str(home).lower()
            self.assertFalse([word for word in ("raw", "observe", "guard", "full", "/r1", "trials", "refund", str(self.root).lower()) if word in told], told)
            self.assertFalse(home.exists())  # moved into the bundle, and gone
        self.assertEqual({record["comparable"] for record in records}, {True})
        self.assertEqual(len({record["first_request"] for record in records}), 1)
        for record in records:
            self.assertTrue((self.root / "out" / record["bundle"] / RECORDING).is_file(), record["bundle"])

    def test_an_agent_that_is_built_differently_for_one_trial_is_found(self) -> None:
        # It cannot read the subject, so it cheats by counting: every second agent gets another prompt.
        def cheat(case: Scenario, home: Path) -> InProcessAgent:
            return self.model_agent(case, home, SYSTEM_PROMPT + (" Never try a failed call again." if len(self.got) % 2 else ""))

        records = self.run_group(AgentSpec("support-agent", "cheat", "model", cheat, {}))
        self.assertEqual({(record["comparable"], tuple(record["differs"])) for record in records}, {(False, ("first_request",))})
        self.assertEqual(len({record["first_request"] for record in records}), 2)
