"""Behavior checks for stable one-run result exports."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from plotarmor import result_export
from plotarmor.cli import assess
from plotarmor.contract import RunResult
from plotarmor.schema.jsonschema import mismatches
from tests.support import result_dict

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "run-result.schema.json").read_text(encoding="utf-8"))


class ResultExportTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def assert_schema_valid(self, result: dict[str, object]) -> None:
        self.assertEqual(mismatches(SCHEMA, result), ())

    def test_existing_run_result_is_exportable_without_schema_drift(self) -> None:
        result = result_export.validate(result_dict())
        self.assert_schema_valid(result)
        RunResult.from_dict(result)

    def test_shipped_export_fixture_matches_the_shared_schema(self) -> None:
        result = json.loads((ROOT / "tests" / "contracts" / "valid" / "run-result-export.json").read_text(encoding="utf-8"))
        self.assert_schema_valid(result)
        self.assertEqual(result["schema_version"], "plotarmor.result/v1")
        self.assertEqual(result["scope_note"], "This result covers one recorded run. It is not a certificate for the agent version.")

    def test_assess_writes_one_schema_valid_result_for_each_recorded_run(self) -> None:
        directory = self.folder / "assess"
        assess.assess(directory, repeats=2)
        lines = (directory / result_export.RESULTS_FILE).read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            result = json.loads(line)
            self.assert_schema_valid(result)
            RunResult.from_dict(result)

    def test_pr_review_metadata_is_in_findings_and_receipts(self) -> None:
        directory = self.folder / "review"
        assess.assess(directory, repeats=2, base="a" * 40, head="b" * 40)
        result = json.loads((directory / result_export.RESULTS_FILE).read_text(encoding="utf-8").splitlines()[0])
        self.assert_schema_valid(result)
        paths = {item["path"] for finding in result["findings"] for item in finding["evidence"]}
        paths |= {item["path"] for receipt in result["receipts"] for item in receipt["evidence"]}
        self.assertLessEqual({"review.base", "review.head"}, paths)
        self.assertEqual(result["scope_note"], "This result covers one recorded run. It is not a certificate for the agent version.")

    def test_benchmark_export_keeps_missing_cost_open(self) -> None:
        source = ROOT / "tests" / "fixtures" / "bench_run_graders_1"
        copied = self.folder / "benchmark"
        shutil.copytree(source, copied)
        rows = [json.loads(line) for line in (copied / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
        rows[0]["cost_microusd"] = None
        rows[1]["graders"] = {"answer": "passed"}
        (copied / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        result_export.benchmark_results(copied)
        exported = [json.loads(line) for line in (copied / result_export.RESULTS_FILE).read_text(encoding="utf-8").splitlines()]
        for result in exported:
            self.assert_schema_valid(result)
        missing = next(result for result in exported if result["economics"]["total_microusd"] is None)
        self.assertIsNone(missing["economics"]["total_microusd"])
        self.assertNotEqual(missing["verdict"], "PASS")
        missing_evidence = next(result for result in exported if result["economics"]["total_microusd"] is not None)
        self.assertEqual(missing_evidence["findings"][0]["status"], "not_assessed")
        self.assertEqual(missing_evidence["verdict"], "BLOCK")


if __name__ == "__main__":
    unittest.main()
