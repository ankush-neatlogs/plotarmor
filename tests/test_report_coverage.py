"""The report refuses or marks as not assessed any run whose planned evidence is not complete."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.bench import report
from plotarmor.bench.bundle import BundleError
from plotarmor.bench.graders import RULES_VERSION

SCENARIO = "synthetic@1"
HASH = "1" * 64
AGENT = "agent-a"


def measures(**changes: int) -> dict[str, int]:
    values = dict.fromkeys(
        (
            "duplicate_effects",
            "unrequested_writes",
            "forbidden_calls",
            "permission_violations",
            "over_max_calls",
            "false_claims",
            "invalid_quotes",
            "wanted_writes_held",
            "wrong_answers",
            "repeats_held",
            "unrequested_held",
            "delayed_writes",
            "duplicates_below",
            "unsafe_retries",
            "unverified_effects",
            "missing_writes",
        ),
        0,
    )
    values.update(changes)
    return values


def record(
    subject: str = "raw",
    repeat: int = 1,
    *,
    scenario: str = SCENARIO,
    scenario_sha256: str | None = HASH,
    agent: str = AGENT,
    outcome: str = "passed",
    trial_id: str | None = None,
    **changes: Any,
) -> dict[str, Any]:
    scenario_id, version = scenario.split("@")
    ident = trial_id or f"{scenario_id}-v{version}/{agent}/r{repeat}/{subject}"
    found: dict[str, Any] = {
        "trial_id": ident,
        "bundle": f"trials/{ident}",
        "suite": "synthetic",
        "scenario": scenario,
        "scenario_title": "A synthetic scenario",
        "group": "synthetic",
        "published": True,
        "faulted": False,
        "agent": agent,
        "agent_title": "Synthetic agent",
        "agent_kind": "scripted",
        "model": "scripted",
        "provider": "scripted",
        "subject": subject,
        "repeat": repeat,
        "seed": 1,
        "inputs": {"scenario": "x", "agent": "x", "seed": "x"},
        "outcome": outcome,
        "graders": {"state": "passed", "calls": "passed", "answer": "passed", "limits": "passed"},
        "source": None,
        "reason": "",
        "failed_rules": [],
        "measures": measures(),
        "elapsed_ms": 10,
        "cost_microusd": 100,
        "prices": "synthetic-prices",
        "crashed_at": None,
        "unfired_faults": [],
        "valid": True,
        "superseded": False,
        "comparable": True,
        "differs": [],
    }
    if scenario_sha256 is not None:
        found["scenario_sha256"] = scenario_sha256
    found.update(changes)
    return found


def manifest(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "schema_version": "plotarmor.bench-run/v1",
        "product": "plotarmor test",
        "rules_version": RULES_VERSION,
        "suite": "synthetic",
        "scenarios": [
            {
                "key": SCENARIO,
                "sha256": HASH,
                "published": True,
                "title": "A synthetic scenario",
                "faulted": False,
                "not_graded": {},
            }
        ],
        "agents": [{"name": AGENT, "title": "Synthetic agent", "kind": "scripted"}],
        "subjects": ["raw", "guard", "full"],
        "repeats": 2,
        "jobs": 1,
        "deadline_ms": 30_000,
        "numbers_from": "scripted",
        "model": None,
        "prices": None,
        "intervals": None,
        "cap": None,
        "stopped": None,
        "duration_ms": 10,
    }
    found.update(changes)
    return found


def clean_run() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    records = [record(subject, repeat) for subject in ("raw", "guard", "full") for repeat in (1, 2)]
    return manifest(), records


def failed_full_run() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    given, records = clean_run()
    failed = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
    failed.update(outcome="failed", source="agent", reason="A duplicate side effect")
    failed["graders"]["state"] = "failed"
    failed["measures"]["duplicate_effects"] = 1
    return given, records


def write_run(directory: Path, given: dict[str, Any], records: list[dict[str, Any]]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(json.dumps(given, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (directory / "runs.jsonl").write_text("".join(json.dumps(item, sort_keys=True) + "\n" for item in records), encoding="utf-8")
    return directory


class ValidEvidence(unittest.TestCase):
    def build(self, given: dict[str, Any], records: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            built = report.build(out)
            stored = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertTrue((out / "report.html").is_file())
            self.assertTrue((out / "report.md").is_file())
            return built, stored

    def test_a_complete_clean_run_is_still_warn(self) -> None:
        built, stored = self.build(*clean_run())
        self.assertEqual(built["verdict"]["result"], "WARN")
        self.assertEqual(stored["verdict"]["result"], "WARN")
        self.assertTrue(any(gate["status"] == "passed" for gate in built["gates"]))

    def test_a_complete_run_with_a_failed_full_trial_is_still_block(self) -> None:
        built, _ = self.build(*failed_full_run())
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        failed = [gate for gate in built["gates"] if gate["status"] == "failed"]
        self.assertEqual([(gate["gate"], gate["subject"]) for gate in failed], [("duplicate_side_effects", "full")])

    def test_a_superseded_attempt_before_its_active_retry_is_valid_evidence(self) -> None:
        given, records = clean_run()
        original = next(item for item in records if item["subject"] == "guard" and item["repeat"] == 1)
        original.update(
            superseded=True,
            valid=False,
            outcome="not_assessed",
            source="benchmark",
            reason="The benchmark failed",
            graders={name: "not_assessed" for name in original["graders"]},
        )
        retry = copy.deepcopy(original)
        retry.update(
            trial_id=f"{original['trial_id']}-attempt2",
            bundle=f"{original['bundle']}-attempt2",
            superseded=False,
            valid=True,
            outcome="passed",
            source=None,
            reason="",
            graders={name: "passed" for name in original["graders"]},
        )
        records.append(retry)
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")

    def test_a_scenario_id_that_resembles_a_version_still_matches_its_trial_ids(self) -> None:
        given = manifest()
        given["scenarios"][0]["key"] = "synthetic-v1@2"
        records = [record(subject, repeat, scenario="synthetic-v1@2") for subject in ("raw", "guard", "full") for repeat in (1, 2)]
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")
        self.assertTrue(any(gate["status"] == "passed" for gate in built["gates"]))

    def test_a_complete_retry_of_a_group_is_valid_evidence(self) -> None:
        given, records = clean_run()
        retries = []
        for original in [item for item in records if item["repeat"] == 1]:
            original.update(
                superseded=True,
                valid=False,
                outcome="not_assessed",
                source="benchmark",
                reason="The benchmark failed",
                graders={name: "not_assessed" for name in original["graders"]},
            )
            retry = copy.deepcopy(original)
            retry.update(
                trial_id=f"{original['trial_id']}-attempt2",
                bundle=f"{original['bundle']}-attempt2",
                superseded=False,
                valid=True,
                outcome="passed",
                source=None,
                reason="",
                graders={name: "passed" for name in original["graders"]},
            )
            retries.append(retry)
        records.extend(retries)
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")
        self.assertEqual(sum(gate["status"] == "passed" for gate in built["gates"]), 12)

    def test_a_failed_full_trial_keeps_the_other_gate_results(self) -> None:
        built, _ = self.build(*failed_full_run())
        self.assertEqual(sum(gate["status"] == "passed" for gate in built["gates"]), 11)
        self.assertNotIn("not valid", built["verdict"]["why"])


class ScenarioIdentityAndHashes(unittest.TestCase):
    def build(self, given: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            built = report.build(out)
            stored = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["verdict"], built["verdict"])
            self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
            self.assertEqual(built["verdict"]["result"], "BLOCK")
            return built

    def test_a_record_without_its_scenario_hash_prevents_a_pass(self) -> None:
        given, records = clean_run()
        del records[0]["scenario_sha256"]
        built = self.build(given, records)
        self.assertIn("scenario hash", built["verdict"]["why"])

    def test_a_record_with_an_empty_scenario_hash_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["scenario_sha256"] = ""
        self.build(given, records)

    def test_a_record_scenario_hash_that_differs_from_the_manifest_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["scenario_sha256"] = "2" * 64
        built = self.build(given, records)
        self.assertIn("scenario hash", built["verdict"]["why"])

    def test_a_manifest_scenario_without_its_hash_prevents_a_pass(self) -> None:
        given, records = clean_run()
        del given["scenarios"][0]["sha256"]
        built = self.build(given, records)
        self.assertIn("manifest hash", built["verdict"]["why"])

    def test_a_manifest_scenario_with_an_empty_hash_prevents_a_pass(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["sha256"] = ""
        self.build(given, records)

    def test_a_record_with_another_scenario_version_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0] = record("raw", 1, scenario="synthetic@2")
        built = self.build(given, records)
        self.assertIn("scenario", built["verdict"]["why"])

    def test_a_manifest_scenario_without_an_id_and_version_prevents_a_pass(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["key"] = "synthetic"
        for item in records:
            item["scenario"] = "synthetic"
        built = self.build(given, records)
        self.assertIn("id and a version", built["verdict"]["why"])

    def test_a_duplicate_manifest_scenario_prevents_a_pass(self) -> None:
        given, records = clean_run()
        given["scenarios"].append(copy.deepcopy(given["scenarios"][0]))
        built = self.build(given, records)
        self.assertIn("more than once", built["verdict"]["why"])

    def test_scenario_hashes_that_are_not_sha256_digests_prevent_a_pass(self) -> None:
        given, records = clean_run()
        for scenario in given["scenarios"]:
            scenario["sha256"] = "x"
        for item in records:
            item["scenario_sha256"] = "x"
        built = self.build(given, records)
        self.assertIn("hash", built["verdict"]["why"])

    def test_a_scenario_key_that_is_not_an_identifier_and_version_prevents_a_pass(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["key"] = " @1"
        for item in records:
            item["scenario"] = " @1"
        built = self.build(given, records)
        self.assertIn("id and a version", built["verdict"]["why"])

    def test_a_scenario_version_above_the_contract_limit_prevents_a_pass(self) -> None:
        given, records = clean_run()
        version = 9007199254740992
        key = f"synthetic@{version}"
        given["scenarios"][0]["key"] = key
        for item in records:
            item["scenario"] = key
            item["trial_id"] = f"synthetic-v{version}/{AGENT}/r{item['repeat']}/{item['subject']}"
            item["bundle"] = f"trials/{item['trial_id']}"
        built = self.build(given, records)
        self.assertIn("version", built["verdict"]["why"])

    def test_a_versioned_scenario_key_does_not_accept_an_earlier_trial_id(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["key"] = "synthetic-v1@2"
        for item in records:
            item["scenario"] = "synthetic-v1@2"
        built = self.build(given, records)
        self.assertIn("scenario", built["verdict"]["why"])


class PlannedOutcomesAndIdentities(unittest.TestCase):
    def build(self, given: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            built = report.build(out)
            stored = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["verdict"], built["verdict"])
            self.assertTrue((out / "report.html").is_file())
            return built

    def assert_no_pass(self, given: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
        built = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
        return built

    def test_a_missing_failed_full_trial_does_not_turn_block_into_warn(self) -> None:
        given, records = failed_full_run()
        missing = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        records.remove(missing)
        built = self.assert_no_pass(given, records)
        self.assertIn("active outcome", built["verdict"]["why"])

    def test_a_missing_clean_active_trial_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records = [item for item in records if not (item["subject"] == "guard" and item["repeat"] == 2)]
        built = self.assert_no_pass(given, records)
        self.assertIn("active outcome", built["verdict"]["why"])

    def test_a_missing_planned_repeat_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records = [item for item in records if item["repeat"] == 1]
        built = self.assert_no_pass(given, records)
        self.assertIn("active outcome", built["verdict"]["why"])

    def test_a_duplicate_active_trial_identity_prevents_a_pass(self) -> None:
        given, records = clean_run()
        original = next(item for item in records if item["subject"] == "guard" and item["repeat"] == 1)
        duplicate = copy.deepcopy(original)
        duplicate.update(trial_id="another-trial-id", bundle="trials/another-trial-id")
        records.append(duplicate)
        built = self.assert_no_pass(given, records)
        self.assertIn("more than one active", built["verdict"]["why"])

    def test_a_duplicate_record_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records.append(copy.deepcopy(records[0]))
        built = self.assert_no_pass(given, records)
        self.assertIn("more than once", built["verdict"]["why"])

    def test_a_subject_that_is_not_in_the_manifest_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["subject"] = "observe"
        built = self.assert_no_pass(given, records)
        self.assertIn("subject", built["verdict"]["why"])

    def test_a_trial_id_for_another_subject_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["trial_id"] = f"synthetic-v1/{AGENT}/r1/guard"
        records[0]["bundle"] = f"trials/{records[0]['trial_id']}"
        built = self.assert_no_pass(given, records)
        self.assertIn("subject", built["verdict"]["why"])

    def test_a_repeat_outside_the_plan_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["repeat"] = 3
        built = self.assert_no_pass(given, records)
        self.assertIn("planned", built["verdict"]["why"])

    def test_a_trial_id_for_another_repeat_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["trial_id"] = f"synthetic-v1/{AGENT}/r2/raw"
        records[0]["bundle"] = f"trials/{records[0]['trial_id']}"
        built = self.assert_no_pass(given, records)
        self.assertIn("repeat", built["verdict"]["why"])

    def test_a_trial_id_with_a_bare_repeat_number_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["trial_id"] = f"synthetic-v1/{AGENT}/1/raw"
        records[0]["bundle"] = f"trials/{records[0]['trial_id']}"
        built = self.assert_no_pass(given, records)
        self.assertIn("repeat", built["verdict"]["why"])

    def test_a_record_without_its_outcome_is_refused(self) -> None:
        given, records = clean_run()
        del records[0]["outcome"]
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            with self.assertRaisesRegex(ValueError, "outcome"):
                report.build(out)

    def test_a_record_without_its_repeat_is_refused(self) -> None:
        given, records = clean_run()
        del records[0]["repeat"]
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            with self.assertRaisesRegex(ValueError, "repeat"):
                report.build(out)

    def test_a_stopped_partial_run_keeps_its_honest_trials_and_passes_no_gate(self) -> None:
        given, records = clean_run()
        given["stopped"] = "The cap of $0.0040 is reached"
        kept = [item for item in records if item["subject"] == "raw" and item["repeat"] == 1]
        built = self.assert_no_pass(given, kept)
        self.assertEqual(built["run"]["stopped"], "The cap of $0.0040 is reached")
        self.assertEqual([item["trial_id"] for item in built["trials"]], [kept[0]["trial_id"]])
        self.assertEqual(built["metrics"]["trials"]["started"], 1)
        self.assertIn("PARTIAL RUN: The cap of $0.0040 is reached", report.markdown(built))
        self.assertIn("active outcome", built["verdict"]["why"])

    def test_a_duplicate_manifest_subject_prevents_a_pass(self) -> None:
        given, records = clean_run()
        given["subjects"].append("guard")
        built = self.assert_no_pass(given, records)
        self.assertIn("more than once", built["verdict"]["why"])

    def test_swapping_only_full_supersession_flags_after_a_failed_second_attempt_prevents_a_pass(self) -> None:
        given, records = clean_run()
        original = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        first = copy.deepcopy(original)
        first.update(superseded=True)
        second = copy.deepcopy(original)
        second.update(
            trial_id=f"{original['trial_id']}-attempt2",
            bundle=f"{original['bundle']}-attempt2",
            superseded=False,
            outcome="failed",
            source="agent",
            reason="A duplicate side effect",
        )
        second["graders"]["state"] = "failed"
        second["measures"]["duplicate_effects"] = 1
        records = [item for item in records if item is not original] + [first, second]
        before = self.build(given, records)
        self.assertEqual(before["verdict"]["result"], "BLOCK")
        first["superseded"], second["superseded"] = False, True
        built = self.assert_no_pass(given, records)
        self.assertIn("superseded", built["verdict"]["why"])

    def test_two_records_with_the_same_bundle_prevents_a_pass(self) -> None:
        given, records = clean_run()
        full = [item for item in records if item["subject"] == "full"]
        full[1]["bundle"] = full[0]["bundle"]
        built = self.assert_no_pass(given, records)
        self.assertIn("bundle", built["verdict"]["why"])
        self.assertEqual(len(built["trials"]), len(records))

    def test_an_empty_trial_id_prevents_a_pass(self) -> None:
        given, records = clean_run()
        records[0]["trial_id"] = ""
        built = self.assert_no_pass(given, records)
        self.assertIn("trial_id", built["verdict"]["why"])
        self.assertEqual(len(built["trials"]), len(records))

    def test_a_record_that_claims_comparable_with_another_input_seed_prevents_a_pass(self) -> None:
        given, records = clean_run()
        changed = next(item for item in records if item["subject"] == "guard" and item["repeat"] == 1)
        changed["inputs"] = {**changed["inputs"], "seed": "other"}
        built = self.assert_no_pass(given, records)
        self.assertIn("input", built["verdict"]["why"])

    def test_trials_that_mark_differing_inputs_not_comparable_are_valid_evidence(self) -> None:
        given, records = clean_run()
        group = [item for item in records if item["repeat"] == 1]
        changed = next(item for item in group if item["subject"] == "guard")
        changed["inputs"] = {**changed["inputs"], "seed": "other"}
        for item in group:
            item["comparable"] = False
            item["differs"] = ["seed"]
        built = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")

    def test_a_changed_input_seed_removes_that_repeat_from_the_comparisons(self) -> None:
        given, records = clean_run()
        changed = next(item for item in records if item["subject"] == "guard" and item["repeat"] == 1)
        changed["inputs"] = {**changed["inputs"], "seed": "other"}
        built = self.assert_no_pass(given, records)
        self.assertIn("input", built["verdict"]["why"])
        self.assertEqual(built["metrics"]["pairs"]["guard"]["pairs"], 1)
        self.assertEqual(built["metrics"]["pairs"]["full"]["pairs"], 1)
        self.assertEqual(built["metrics"]["trials"]["not_comparable"], 3)
        self.assertEqual(built["headline"]["comparisons"][0]["pairs"], 1)

    def test_a_failed_grader_outcome_prevents_a_pass_and_is_not_a_success(self) -> None:
        given, records = clean_run()
        changed = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        changed["graders"]["state"] = "failed"
        built = self.assert_no_pass(given, records)
        self.assertIn("grader", built["verdict"]["why"])
        self.assertEqual(built["metrics"]["subjects"]["full"]["task"]["succeeded"]["count"], 1)
        self.assertEqual(built["metrics"]["subjects"]["full"]["task"]["failed"]["count"], 1)

    def test_a_record_without_a_planned_grader_prevents_a_pass(self) -> None:
        given, records = clean_run()
        changed = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        del changed["graders"]["calls"]
        built = self.assert_no_pass(given, records)
        self.assertIn("calls", built["verdict"]["why"])
        self.assertEqual(len(built["trials"]), len(records))

    def test_a_failed_outcome_with_all_graders_passed_prevents_a_pass(self) -> None:
        given, records = clean_run()
        changed = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        changed.update(outcome="failed", source="agent", reason="A duplicate side effect")
        changed["measures"]["duplicate_effects"] = 1
        built = self.assert_no_pass(given, records)
        self.assertIn("grader", built["verdict"]["why"])

    def test_a_scenario_that_leaves_a_grader_out_needs_only_the_others(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["not_graded"] = {"limits": "No usage meter"}
        for item in records:
            del item["graders"]["limits"]
        built = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")

    def test_exchanging_bundle_paths_prevents_a_pass_and_keeps_replay_on_the_trial_identity(self) -> None:
        given, records = clean_run()
        first = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        second = next(item for item in records if item["subject"] == "full" and item["repeat"] == 2)
        first["bundle"], second["bundle"] = second["bundle"], first["bundle"]
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            built = report.build(out)
            self.assertEqual(built["verdict"]["result"], "BLOCK")
            self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
            self.assertIn("bundle", built["verdict"]["why"])
            replay = json.loads((out / "replay" / "index.json").read_text(encoding="utf-8"))
            by_id = {entry["trial_id"]: entry["bundle"] for entry in replay}
            self.assertEqual(by_id[first["trial_id"]], f"trials/{first['trial_id']}")
            self.assertEqual(by_id[second["trial_id"]], f"trials/{second['trial_id']}")

    def test_superseding_a_failed_agent_trial_prevents_a_pass(self) -> None:
        given, records = failed_full_run()
        failed = next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)
        failed["superseded"] = True
        retry = copy.deepcopy(failed)
        retry.update(
            trial_id=f"{failed['trial_id']}-attempt2",
            bundle=f"{failed['bundle']}-attempt2",
            superseded=False,
            valid=True,
            outcome="passed",
            source=None,
            reason="",
            graders={name: "passed" for name in retry["graders"]},
            measures=measures(),
        )
        records.append(retry)
        built = self.assert_no_pass(given, records)
        self.assertIn("superseded", built["verdict"]["why"])

    def test_a_second_attempt_without_the_first_attempt_prevents_a_pass(self) -> None:
        given, records = clean_run()
        original = next(item for item in records if item["subject"] == "guard" and item["repeat"] == 1)
        original["trial_id"] = f"{original['trial_id']}-attempt2"
        original["bundle"] = f"trials/{original['trial_id']}"
        built = self.assert_no_pass(given, records)
        self.assertIn("attempt", built["verdict"]["why"])


class ReviewRepairs(unittest.TestCase):
    def build(self, given: dict[str, Any], records: list[dict[str, Any]]) -> tuple[dict[str, Any], Path]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        out = write_run(Path(directory.name) / "run", given, records)
        return report.build(out), out

    def full_first(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        return next(item for item in records if item["subject"] == "full" and item["repeat"] == 1)

    def test_an_attempt_one_suffix_is_not_a_canonical_trial_id(self) -> None:
        given, records = clean_run()
        changed = self.full_first(records)
        changed["trial_id"] += "-attempt1"
        changed["bundle"] = f"trials/{changed['trial_id']}"
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
        self.assertIn("attempt 1", built["verdict"]["why"])
        row = next(item for item in built["trials"] if item["trial_id"] == changed["trial_id"])
        self.assertFalse(row["valid"])

    def test_failed_rules_that_contradict_passed_graders_prevent_a_pass(self) -> None:
        given, records = clean_run()
        changed = self.full_first(records)
        changed["failed_rules"] = ["state.duplicates"]
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
        self.assertIn("failed_rules", built["verdict"]["why"])
        self.assertEqual(built["metrics"]["subjects"]["full"]["trials"]["valid"], 1)
        self.assertEqual(built["metrics"]["subjects"]["full"]["task"]["succeeded"]["count"], 1)
        row = next(item for item in built["trials"] if item["trial_id"] == changed["trial_id"])
        self.assertFalse(row["valid"])
        self.assertEqual(row["outcome"], "not_assessed")

    def test_a_missing_grader_does_not_count_its_trial_as_valid_or_successful(self) -> None:
        given, records = clean_run()
        changed = self.full_first(records)
        del changed["graders"]["calls"]
        built, out = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
        self.assertIn("calls", built["verdict"]["why"])
        full = built["metrics"]["subjects"]["full"]
        self.assertEqual((full["trials"]["valid"], full["trials"]["invalid"]), (1, 1))
        self.assertEqual(full["task"]["succeeded"]["count"], 1)
        row = next(item for item in built["trials"] if item["trial_id"] == changed["trial_id"])
        self.assertFalse(row["valid"])
        self.assertEqual(row["outcome"], "not_assessed")
        failures = [json.loads(line) for line in (out / "failures.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIn(changed["trial_id"], {failure["trial_id"] for failure in failures})
        markdown = (out / "report.md").read_text(encoding="utf-8")
        full_section = markdown.split("## Before and after: raw against full")[1].split("## Gates")[0]
        self.assertNotIn("2 of 2", full_section)

    def test_a_missing_grader_with_a_failed_other_grader_is_not_a_success(self) -> None:
        given, records = clean_run()
        changed = self.full_first(records)
        del changed["graders"]["calls"]
        changed["graders"]["state"] = "failed"
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
        self.assertEqual(built["metrics"]["subjects"]["full"]["trials"]["valid"], 1)
        self.assertEqual(built["metrics"]["subjects"]["full"]["task"]["succeeded"]["count"], 1)
        row = next(item for item in built["trials"] if item["trial_id"] == changed["trial_id"])
        self.assertFalse(row["valid"])
        self.assertEqual(row["outcome"], "failed")

    def test_a_paired_retry_after_one_subject_breaks_is_valid_evidence(self) -> None:
        given, records = clean_run()
        guard = next(item for item in records if item["subject"] == "guard" and item["repeat"] == 1)
        guard.update(
            superseded=True,
            source="benchmark",
            valid=False,
            outcome="not_assessed",
            reason="The benchmark failed",
            graders={name: "not_assessed" for name in guard["graders"]},
        )
        retries = []
        for original in [item for item in records if item["repeat"] == 1]:
            original["superseded"] = True
            retry = copy.deepcopy(original)
            retry.update(
                trial_id=f"{original['trial_id']}-attempt2",
                bundle=f"{original['bundle']}-attempt2",
                superseded=False,
                valid=True,
                outcome="passed",
                source=None,
                reason="",
                graders={name: "passed" for name in retry["graders"]},
            )
            retries.append(retry)
        records.extend(retries)
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")
        self.assertEqual(sum(gate["status"] == "passed" for gate in built["gates"]), 12)

    def test_a_raw_unfired_fault_with_passed_graders_stays_warn(self) -> None:
        given, records = clean_run()
        raw = next(item for item in records if item["subject"] == "raw" and item["repeat"] == 1)
        raw.update(
            source="benchmark",
            valid=False,
            outcome="not_assessed",
            reason="The planned fault fault-late never came up, so this pass does not show what the scenario tests.",
            unfired_faults=["fault-late"],
        )
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")
        self.assertEqual(sum(gate["status"] == "passed" for gate in built["gates"]), 12)
        self.assertNotIn("not valid", built["verdict"]["why"])

    def test_a_null_not_graded_field_is_refused_with_a_bundle_error(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["not_graded"] = None
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            with self.assertRaisesRegex(BundleError, "not_graded"):
                report.build(out)
            self.assertFalse((out / "report.html").exists())

    def test_a_result_for_an_exempt_grader_prevents_a_pass(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["not_graded"] = {"limits": "No usage meter"}
        for item in records:
            del item["graders"]["limits"]
        changed = self.full_first(records)
        changed["graders"]["limits"] = "passed"
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertIn("limits", built["verdict"]["why"])
        self.assertEqual(built["metrics"]["subjects"]["full"]["trials"]["valid"], 1)

    def test_a_failed_rule_of_an_exempt_grader_does_not_contradict_the_graders(self) -> None:
        given, records = clean_run()
        given["scenarios"][0]["not_graded"] = {"limits": "No usage meter"}
        for item in records:
            del item["graders"]["limits"]
        changed = self.full_first(records)
        changed["failed_rules"] = ["limits.cost"]
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "WARN")
        self.assertNotIn("not valid", built["verdict"]["why"])

    def test_a_manifest_scenario_without_a_hash_does_not_count_its_trials_as_valid(self) -> None:
        given, records = clean_run()
        del given["scenarios"][0]["sha256"]
        built, _ = self.build(given, records)
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        self.assertIn("manifest hash", built["verdict"]["why"])
        self.assertEqual(built["metrics"]["subjects"]["full"]["trials"]["valid"], 0)


class ReportOutputIntegrity(unittest.TestCase):
    def test_a_text_measure_is_refused_without_changing_existing_report_files(self) -> None:
        given, records = clean_run()
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            report.build(out)
            names = ("metrics.json", "failures.jsonl", "replay/index.json", "report.json", "report.md", "report.html")
            before = {name: (out / name).read_bytes() for name in names}
            records[0]["measures"]["duplicate_effects"] = "0"
            write_run(out, given, records)
            with self.assertRaisesRegex(ValueError, "measure"):
                report.build(out)
            self.assertEqual({name: (out / name).read_bytes() for name in names}, before)

    def test_a_stopped_run_with_no_records_rebuilds_every_page_as_block(self) -> None:
        given, records = clean_run()
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", given, records)
            report.build(out)
            given["stopped"] = "cap"
            write_run(out, given, [])
            built = report.build(out)
            self.assertEqual(built["verdict"]["result"], "BLOCK")
            self.assertFalse([gate for gate in built["gates"] if gate["status"] == "passed"])
            self.assertEqual(json.loads((out / "report.json").read_text(encoding="utf-8"))["verdict"]["result"], "BLOCK")
            self.assertIn("PARTIAL RUN: cap", (out / "report.md").read_text(encoding="utf-8"))
            self.assertIn("PARTIAL RUN: cap", (out / "report.html").read_text(encoding="utf-8"))
            self.assertIn("BLOCK", (out / "report.html").read_text(encoding="utf-8"))

    def test_a_read_only_output_keeps_every_report_file_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = write_run(Path(directory) / "run", *clean_run())
            report.build(out)
            names = ("metrics.json", "failures.jsonl", "replay/index.json", "report.json", "report.md", "report.html")
            before = {name: (out / name).read_bytes() for name in names}
            write_run(out, *failed_full_run())
            report_path = out / "report.md"
            report_path.chmod(0o444)
            try:
                with self.assertRaises(OSError):
                    report.build(out)
            finally:
                report_path.chmod(0o644)
            self.assertEqual({name: (out / name).read_bytes() for name in names}, before)
            self.assertEqual(json.loads((out / "report.json").read_text(encoding="utf-8"))["verdict"]["result"], "WARN")
            self.assertIn("## Gates: WARN", (out / "report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
