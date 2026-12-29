"""Offline rerun manifest tests with synthetic commands and ledgers."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from measurements import rerun_manifest


class RerunManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.immutable = {
            "plan_sha256": "a" * 64,
            "external": {"benchmark_commit": "b" * 40, "tasks_sha256": "c" * 64},
            "plotarmor": {"commit": "d" * 40, "trees": {"src/plotarmor/shield": "e" * 64}},
            "selection": {"tasks": ["one", "two"]},
            "declarations": {"suite": {"version": "1", "sha256": "f" * 64}},
            "model": {"name": "synthetic/model"},
            "provider": {"name": "fake", "settings": {"temperature": 0}},
            "caps": {"synthetic/model": 2},
            "ledgers": {"synthetic": str(self.root / "ledger.jsonl")},
        }
        self.commands = {"raw": [SimpleNamespace(arguments=["fake", "--unit", "one"])], "guard": []}

    def test_prepare_is_atomic_and_freezes_the_immutable_evidence(self) -> None:
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, self.immutable, self.commands)
        self.assertTrue(path.is_file())
        self.assertEqual(json.loads(path.read_text())["schema_version"], rerun_manifest.SCHEMA)
        self.assertEqual(manifest.pending(), {"raw:0"})
        changed = {**self.immutable, "selection": {"tasks": ["other"]}}
        with self.assertRaisesRegex(rerun_manifest.ManifestError, "immutable rerun evidence changed"):
            rerun_manifest.Manifest.prepare(path, changed, self.commands)

    def test_resume_binding_refuses_changed_dispatch_units(self) -> None:
        path = rerun_manifest.manifest_path(self.root, "sample")
        rerun_manifest.Manifest.prepare(path, self.immutable, self.commands)
        changed = {"raw": [SimpleNamespace(arguments=["fake", "--unit", "changed"])]}
        with self.assertRaisesRegex(rerun_manifest.ManifestError, "dispatch units changed"):
            rerun_manifest.Manifest.prepare(path, self.immutable, changed)

    def test_stop_persists_reason_and_resume_units(self) -> None:
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, self.immutable, self.commands)
        manifest.begin("raw:0")
        manifest.stop("fake provider stopped")
        saved = json.loads(path.read_text())
        self.assertEqual(saved["lifecycle"], {"state": "stopped", "stop_reason": "fake provider stopped"})
        self.assertEqual(saved["resume_units"], ["raw:0"])

    def test_reservation_ids_are_unique_and_persisted(self) -> None:
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, self.immutable, self.commands)
        manifest.record_reservation("reservation-1")
        with self.assertRaisesRegex(rerun_manifest.ManifestError, "reservation ID already recorded"):
            manifest.record_reservation("reservation-1")
        self.assertEqual(json.loads(path.read_text())["reservations"], ["reservation-1"])

    def test_legacy_ledger_refuses_preflight(self) -> None:
        ledger = self.root / "ledger.jsonl"
        ledger.write_text(json.dumps({"usd": 1}) + "\n")
        with self.assertRaises(rerun_manifest.LegacyLedgerError):
            rerun_manifest.validate_ledgers({"synthetic": ledger}, resume=True)

    def test_direct_runners_refuse_without_the_start_manifest(self) -> None:
        from measurements.acid_bench import __main__ as acid
        from measurements.saferetry import run as saferetry
        from measurements.tau2 import gate
        from measurements.tau2 import run as tau2

        for name in (rerun_manifest.MANIFEST_ENV, rerun_manifest.UNIT_ENV):
            os.environ.pop(name, None)
        with self.assertRaisesRegex(rerun_manifest.ManifestError, "measurements.start"):
            acid.run(SimpleNamespace(bench=self.root))
        with (
            mock.patch.object(sys, "argv", ["run.py", "--repo", str(self.root), "--out", str(self.root / "out")]),
            self.assertRaisesRegex(rerun_manifest.ManifestError, "measurements.start"),
        ):
            saferetry.main()
        with (
            mock.patch.object(tau2, "checked", return_value=self.root),
            mock.patch.object(
                sys, "argv", ["tau2", "--repo", str(self.root), "--out", str(self.root / "out"), "run"]
            ),
            self.assertRaisesRegex(rerun_manifest.ManifestError, "measurements.start"),
        ):
            tau2.main()
        with self.assertRaisesRegex(rerun_manifest.ManifestError, "measurements.start"):
            gate.run(mock.Mock(), ["--out", str(self.root / "out")])

    def test_bound_runner_refuses_changed_command(self) -> None:
        immutable = {**self.immutable, "selection": {"benchmark": "synthetic", "model": "sample"}}
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, immutable, self.commands)
        manifest.begin("raw:0")
        with mock.patch.dict(os.environ, rerun_manifest.bound_environment(manifest, "raw:0")):
            with self.assertRaisesRegex(rerun_manifest.ManifestError, "does not match the started command"):
                rerun_manifest.require_bound("synthetic", ["fake", "--unit", "changed"])

    def test_reports_require_manifest_acceptance(self) -> None:
        for benchmark in ("acid_bench", "saferetry", "tau2"):
            with self.subTest(benchmark=benchmark):
                root = self.root / benchmark
                immutable = {**self.immutable, "selection": {"benchmark": benchmark, "model": "sample"}}
                path = rerun_manifest.manifest_path(root, "sample")
                manifest = rerun_manifest.Manifest.prepare(path, immutable, self.commands)
                manifest.finish("raw:0", 0)
                result = rerun_manifest.accept_report(root, benchmark, "sample")
                self.assertEqual(result["status"], "not_assessed")


    def test_reports_keep_comparison_when_one_request_was_refused(self) -> None:
        from measurements.acid_bench import report

        immutable = {**self.immutable, "selection": {"benchmark": "acid_bench", "model": "sample"}}
        ledger = self.root / "ledger.jsonl"
        usage = self.root / "usage.jsonl"
        budget = {"model": "synthetic/model", "cap": 6.0, "in": 1.0, "out": 2.0, "max": 3_000_000}
        ledger.write_text(
            "".join(
                json.dumps(row) + "\n"
                for row in (
                    {"kind": "reserve", "reservation": "reservation-refused", "usd": 0, "request_bytes": 0, "budget": budget},
                    {"kind": "settle", "reservation": "reservation-refused", "usd": 0, "known": False, "note": "HTTP 503"},
                )
            )
        )
        usage.write_text("")
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, immutable, self.commands)
        manifest.finish("raw:0", 0)
        with mock.patch.object(report, "_one", return_value="comparison"):
            result = report.report(self.root, ["sample"], {"synthetic": usage})
        self.assertIn("comparison", result)
        self.assertIn("spend not assessed", result)


        from measurements.saferetry import report

        immutable = {**self.immutable, "selection": {"benchmark": "saferetry", "model": "sample"}}
        rerun_manifest.Manifest.prepare(rerun_manifest.manifest_path(self.root, "one"), immutable, self.commands)
        nested = self.root / "nested"
        rerun_manifest.Manifest.prepare(rerun_manifest.manifest_path(nested, "two"), immutable, self.commands)
        result = report.compare(nested / "raw.jsonl", nested / "guard.jsonl")
        self.assertIn("NOT COMPARED", result)
        self.assertIn("conflicting rerun manifests", result)

    def test_missing_usage_or_charge_evidence_is_not_assessed(self) -> None:
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, self.immutable, self.commands)
        manifest.finish("raw:0", 0)
        result = rerun_manifest.accept_result(path, {})
        self.assertEqual(result["status"], "not_assessed")
        self.assertIn("missing usage or charge evidence", result["reason"])

    def test_reconciliation_accepts_matching_fake_provider_evidence(self) -> None:
        ledger = self.root / "ledger.jsonl"
        usage = self.root / "usage.jsonl"
        budget = {"model": "synthetic/model", "cap": 6.0, "in": 1.0, "out": 2.0, "max": 3_000_000}
        ledger.write_text(
            "".join(
                json.dumps(row) + "\n"
                for row in (
                    {"kind": "reserve", "reservation": "reservation-1", "usd": 6.0, "request_bytes": 0, "budget": budget},
                    {"kind": "settle", "reservation": "reservation-1", "usd": 0.000003, "known": True, "input_tokens": 1, "output_tokens": 1},
                )
            ),
        )
        usage.write_text(json.dumps({"id": "response-1", "reservation": "reservation-1", "model": "synthetic/model", "input_tokens": 1, "output_tokens": 1}) + "\n")
        path = rerun_manifest.manifest_path(self.root, "sample")
        manifest = rerun_manifest.Manifest.prepare(path, self.immutable, self.commands)
        manifest.finish("raw:0", 0)
        result = rerun_manifest.accept_result(path, {"synthetic": usage})
        self.assertEqual(result["status"], "accepted")


if __name__ == "__main__":
    unittest.main()
