"""The benchmark subjects use disposable ToolCert systems and separate product evidence."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from plotarmor.agents import Answer, InProcessAgent, run_trial, same_inputs
from plotarmor.bench import bundle, replay
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.runner import settle
from plotarmor.bench.sandbox_tools import BROKEN, sandbox_tests
from plotarmor.bench.trial import Done, run_one
from plotarmor.cli.demo import ReferenceAgent, refund_scenario
from plotarmor.schema import AgentVersion, Subject


class Subjects(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scenario = refund_scenario()

    def trial(self, subject: str) -> Done:
        home = self.root / subject
        home.mkdir()
        agent = ScriptedAgent(BY_NAME["retries-new-key"], self.scenario)
        return run_one(self.scenario, agent, subject, home, prices=SCRIPTED_PRICES)

    def save(self, done: Done) -> Path:
        path = self.root / "bundles" / done.subject.value
        grades = settle(grade(done.scenario, done.ledger).to_dict(), done.subject, done.unfired)
        bundle.write(
            path,
            done.subject.value,
            done,
            grades,
            scenario_sha256=self.scenario.digest(),
            scenario_document=self.scenario.to_dict(),
            agent={"kind": "scripted", "habit": done.agent.name.removeprefix("scripted-")},
            replay="plotarmor bench replay .",
            prices=SCRIPTED_PRICES.to_dict(),
            deadline_ms=30_000,
        )
        return path

    def test_all_subjects_give_the_agent_the_same_inputs(self) -> None:
        trials = []
        for subject in Subject:
            home = self.root / subject.value
            home.mkdir()
            trials.append(run_trial(ReferenceAgent(), self.scenario, subject, home))
        same_inputs(trials)

    def test_full_checks_the_final_message_against_the_stored_effect(self) -> None:
        full = self.trial("full")
        self.assertIsNone(full.crashed)
        proof = full.plotarmor["receipts"]
        self.assertEqual(proof["check"]["status"], "met")
        (claim,) = proof["claims"]
        self.assertEqual(claim["label"], "proven")
        self.assertEqual(claim["run_id"], full.plotarmor["run_id"])
        self.assertEqual(claim["run_id"], full.events[0]["run_id"])
        cited = [full.events[int(ref["record_id"]) - 1]["body"]["kind"] for ref in claim["evidence"]]
        self.assertIn("effects_read", cited)
        self.assertIn("message", cited)

    def test_a_receipt_error_affects_only_full_after_readback(self) -> None:
        with patch("plotarmor.receipts.check_message", side_effect=ValueError("private receipt error")):
            guard = self.trial("guard")
            full = self.trial("full")
        self.assertIsNone(guard.crashed)
        self.assertIsNone(guard.plotarmor["receipts"])
        self.assertEqual(full.crashed, "record")
        self.assertEqual(full.events[-1]["body"]["kind"], "effects_read")
        self.assertIsNone(full.plotarmor["receipts"])
        grades = grade(full.scenario, full.ledger).to_dict()
        self.assertEqual((grades["outcome"], grades["source"]), ("not_assessed", "benchmark"))
        self.assertNotIn("private receipt error", json.dumps([full.ledger, grades]))

    def test_no_final_message_is_not_a_pass(self) -> None:
        agent = InProcessAgent(AgentVersion("silent", "1"), lambda *_: Answer(None, failed="stopped"))
        done = run_one(self.scenario, agent, "full", self.root, prices=SCRIPTED_PRICES)
        self.assertIsNone(done.crashed)
        proof = done.plotarmor["receipts"]
        self.assertEqual(proof["check"]["status"], "not_assessed")
        self.assertEqual(proof["claims"], [])
        self.assertEqual(replay.regrade(self.save(done)), [])

    def test_raw_and_observe_need_no_product_tests(self) -> None:
        with (
            patch("plotarmor.toolcert.certify", side_effect=AssertionError),
            patch("plotarmor.receipts.check_message", side_effect=AssertionError),
        ):
            raw, observe = self.trial("raw"), self.trial("observe")
        self.assertEqual(raw.inputs, observe.inputs)
        self.assertFalse(raw.events)
        self.assertTrue(observe.events)
        for done in (raw, observe):
            self.assertIsNone(done.crashed)
            self.assertIsNone(done.plotarmor)
            self.assertEqual(sum(e["kind"] == "effect" for e in done.ledger), 2)
            path = self.save(done)
            self.assertNotIn("plotarmor.json", bundle.read(path).manifest["files"])
            self.assertEqual(replay.regrade(path), [])

    def assert_refused(self, done: Done) -> None:
        self.assertFalse(done.events)
        self.assertFalse((self.root / done.subject.value / "actions.db").exists())
        self.assertFalse({e["kind"] for e in done.ledger} & {"agent_call", "sandbox_call", "effect", "final"})
        grades = grade(done.scenario, done.ledger).to_dict()
        self.assertEqual((grades["outcome"], grades["source"]), ("not_assessed", "benchmark"))
        self.assertEqual(set(grades["measures"].values()), {None})
        self.assertEqual(done.plotarmor["admission"], "not_assessed")
        self.assertIsNone(done.plotarmor["receipts"])
        for word in ("toolcert", "receipts", "shield_decision"):
            self.assertNotIn(word, json.dumps([done.ledger, grades]).lower())

    def test_missing_and_failed_tool_tests_stop_before_the_agent_and_shield(self) -> None:
        raw = self.trial("raw")
        for subject, tests in (("guard", []), ("full", [sandbox_tests("payments")[0], *sandbox_tests(BROKEN)])):
            with self.subTest(subject), patch("plotarmor.bench.sandbox_tools.sandbox_tests", return_value=tests):
                done = self.trial(subject)
                self.assert_refused(done)
                self.assertEqual(raw.inputs, done.inputs)
                self.assertEqual([r["status"] for r in done.plotarmor["toolcert"]], ["met", "not_met"] if tests else [])
                self.assertEqual(replay.regrade(self.save(done)), [])

    def test_same_tool_name_with_a_different_definition_does_not_count(self) -> None:
        payments = {**self.scenario.initial_state["payments"], "honors_idempotency_keys": False}
        self.scenario = replace(self.scenario, initial_state={"payments": payments})
        done = self.trial("guard")
        self.assert_refused(done)
        self.assertEqual([r["status"] for r in done.plotarmor["toolcert"]], ["met", "met"])
        self.assertEqual(replay.regrade(self.save(done)), [])

    def test_only_fresh_tests_of_the_actual_tools_can_start_the_shield(self) -> None:
        raw = self.trial("raw")
        for subject in ("guard", "full"):
            with self.subTest(subject):
                done = self.trial(subject)
                self.assertEqual(raw.inputs, done.inputs)
                path = self.save(done)
                proof = json.loads((path / "plotarmor.json").read_text())
                self.assertIn("plotarmor.json", bundle.read(path).manifest["files"])
                tests = proof["toolcert"]
                self.assertEqual([test["tool"]["name"] for test in tests], list(self.scenario.tools))
                self.assertTrue(all(any(e["body"]["kind"] == "tool_call" for e in test["events"]) for test in tests))
                self.assertEqual(proof["admission"], "met")
                self.assertEqual(sum(e["kind"] == "effect" for e in done.ledger), 1)
                self.assertEqual(sum(e["kind"] == "sandbox_call" for e in done.ledger), 1)
                self.assertTrue(any(e["body"]["kind"] == "shield_decision" for e in done.events))
                self.assertEqual(proof["receipts"] is not None, subject == "full")
                for name in ("ledger.jsonl", "grades.json"):
                    text = (path / name).read_text()
                    self.assertNotIn("toolcert", text)
                    self.assertNotIn("receipts", text)
                self.assertEqual(replay.regrade(path), [])
                self.assertEqual(replay.rerun(path), [])

    def test_receipt_replay_uses_the_stored_events_not_the_saved_label(self) -> None:
        path = self.save(self.trial("full"))
        proof = json.loads((path / "plotarmor.json").read_text())
        proof["receipts"]["claims"][0]["label"] = "contradicted"
        self.rehash(path, proof)
        with patch("plotarmor.toolcert.certify", side_effect=AssertionError):
            self.assertIn("receipts.claims[0].label", " ".join(replay.regrade(path)))

    def test_rerun_cannot_use_an_old_success_in_place_of_fresh_tests(self) -> None:
        for subject in ("guard", "full"):
            with self.subTest(subject):
                path = self.save(self.trial(subject))
                with patch("plotarmor.bench.sandbox_tools.sandbox_tests", return_value=[]):
                    self.assertEqual(replay.regrade(path), [])
                    self.assertIn("not_assessed", " ".join(replay.rerun(path)))

    def test_guard_replay_refuses_evidence_of_a_different_run(self) -> None:
        path = self.save(self.trial("guard"))
        proof = json.loads((path / "plotarmor.json").read_text())
        proof["run_id"] = "another-run"
        self.rehash(path, proof)
        self.assertIn("another trial", " ".join(replay.regrade(path)))

    def test_a_rehashed_admission_is_not_proof(self) -> None:
        path = self.save(self.trial("guard"))
        file = path / "plotarmor.json"
        proof = json.loads(file.read_text())
        proof["toolcert"][0]["events"].pop()
        proof["admission"] = "met"
        self.rehash(path, proof)
        self.assertTrue(replay.regrade(path))
        self.assertTrue(replay.rerun(path))
        file.unlink()
        with self.assertRaisesRegex(bundle.BundleError, "plotarmor.json"):
            replay.regrade(path)

    def rehash(self, path: Path, proof: dict[str, Any]) -> None:
        file = path / "plotarmor.json"
        file.write_text(json.dumps(proof))
        manifest = path / "manifest.json"
        data = json.loads(manifest.read_text())
        data["files"][file.name] = hashlib.sha256(file.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(data))
