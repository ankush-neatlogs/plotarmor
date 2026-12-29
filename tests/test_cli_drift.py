"""CLI-009: `plotarmor drift` compares the runs in an event file with the certificate in a directory."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import certificate, cli
from plotarmor.agents.trial import LEGACY_PROJECT, ORGANIZATION, PROJECT
from plotarmor.cli import drift as drift_module
from plotarmor.cli import show
from plotarmor.cli.records import DirectoryRecords
from plotarmor.contract import Verdict
from plotarmor.runtime import SqliteEventStore
from plotarmor.schema import DriftReport, Event, Plane
from tests import certificate_support
from tests.certificate_support import AGENT, REFUND
from tests.test_assess import NOT_INSTALLED, without_signatures
from tests.test_cli_records import SCOPE, signed_directory

HOUR = 60 * 60 * 1000


def live(run_id: str = "live-1", *, hours_ago: float = 1, scope: tuple[str, str] = SCOPE, **changes: Any) -> list[Event]:
    """A good production run of the certified agent."""
    at = time.time_ns() // 1_000_000 - int(hours_ago * HOUR)
    with mock.patch.multiple(certificate_support, ORG=scope[0], PROJECT=scope[1]):
        return certificate_support.good_run(run_id, at, **{"plane": Plane.PRODUCTION, **changes})


class DriftCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.directory, self.events = self.folder / "certified", self.folder / "events.db"
        self.certificate_id, self.assessment_id = signed_directory(self.directory)

    def record(self, *runs: list[Event]) -> None:
        store = SqliteEventStore(self.events)
        for run in runs:
            for event in run:
                store.append(event)
        store.close()

    def drift(self, *more: str) -> tuple[int, str, str]:
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            code = cli.main(["drift", str(self.directory), str(self.events), *more])
        return code, out.getvalue(), errors.getvalue()

    def report(self) -> tuple[int, dict[str, Any]]:
        code, out, _ = self.drift("--json")
        return code, json.loads(out)

    def test_the_certified_agent_has_no_drift(self) -> None:
        self.record(live("live-1"), live("live-2"))
        before = {path: path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}
        code, out, err = self.drift()
        self.assertEqual((code, err), (0, ""), out)
        self.assertTrue(out.startswith("PASS: refund-agent, version 1.4.0, is what was tested.\n2 production runs in 7 days"), out)
        self.assertIn(self.certificate_id, out)
        self.assertNotIn("DRIFT", out)
        after = {path: path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}
        self.assertGreater(len(after), len(before))
        stored = DirectoryRecords(self.directory).every(*SCOPE, DriftReport)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].run_ids, ("live-1", "live-2"))
        self.assertIsNotNone(stored[0].created_at_ms)
        shown = show.Shown(self.directory).answer("GET", "/v1/drift-reports", {"certificate_id": self.certificate_id, "limit": "1"})
        self.assertEqual(shown["records"][0]["report_id"], stored[0].report_id)
        code, found = self.report()
        self.assertEqual((code, found["verdict"], found["schema_version"]), (0, "PASS", "plotarmor.drift-check/v1"))
        (one,) = found["compared"]
        self.assertEqual(DriftReport.from_dict(one["report"]).run_ids, ("live-1", "live-2"))

    def test_command_keeps_each_reading(self) -> None:
        run = live("live-1")
        self.record(run)
        assert run[0].at_ms is not None
        first_now = run[0].at_ms + 60 * 60 * 1000
        drift_module.main(str(self.directory), str(self.events), days=7, as_json=False, now_ms=first_now)
        drift_module.main(str(self.directory), str(self.events), days=7, as_json=False, now_ms=first_now + 1)
        reports = DirectoryRecords(self.directory).every(*SCOPE, DriftReport)
        self.assertEqual(len(reports), 2)
        self.assertEqual([report.created_at_ms for report in reports], [first_now + 1, first_now])

    def test_newest_report_order_ignores_report_id(self) -> None:
        self.record(live("live-1"))
        now = time.time_ns() // 1_000_000
        compared, _ = drift_module.check(str(self.directory), str(self.events), drift_module.Window(now - 7 * 24 * HOUR, now + 1))
        report = compared[0].report
        assert report is not None
        old = replace(report, report_id="zz-good-1", created_at_ms=100, window=replace(report.window, to_ms=report.window.from_ms + 2))
        new = replace(report, report_id="aa-good-2", created_at_ms=200, window=replace(report.window, to_ms=report.window.from_ms + 1))
        window = replace(report, report_id="aa-window", created_at_ms=300, window=replace(report.window, to_ms=report.window.from_ms + 2))
        same = replace(report, report_id="zz-id", created_at_ms=300, window=replace(report.window, to_ms=report.window.from_ms + 2))
        low = replace(report, report_id="aa-low", created_at_ms=300, window=replace(report.window, to_ms=report.window.from_ms + 1))
        records = DirectoryRecords(self.directory)
        for item in (old, new, window, same, low):
            records.put(*SCOPE, item)
        found = records.every(*SCOPE, DriftReport)
        self.assertEqual([item.report_id for item in found], ["zz-id", "aa-window", "aa-low", "aa-good-2", "zz-good-1"])
        shown = show.Shown(self.directory).answer("GET", "/v1/drift-reports", {"certificate_id": self.certificate_id, "limit": "5"})
        self.assertEqual([item["report_id"] for item in shown["records"]], ["zz-id", "aa-window", "aa-low", "aa-good-2", "zz-good-1"])

    def test_no_drift_report_is_an_empty_page(self) -> None:
        shown = show.Shown(self.directory).answer("GET", "/v1/drift-reports", {"certificate_id": self.certificate_id, "limit": "1"})
        self.assertEqual(shown, {"records": [], "next_cursor": None})

    def test_another_model_or_version_or_tool_is_drift(self) -> None:
        changed = replace(REFUND, timeout_ms=(REFUND.timeout_ms or 0) + 1)
        other_tool = live("live-1")
        other_tool[0] = replace(other_tool[0], body=replace(other_tool[0].body, tools=(changed,)))  # type: ignore[type-var]
        cases = {
            "model": live("live-1", agent=replace(AGENT, model="scripted-2")),
            "version": live("live-1", agent=replace(AGENT, version="1.5.0")),
            "tools": other_tool,
        }
        for what, run in cases.items():
            with self.subTest(what):
                self.events.unlink(missing_ok=True)
                self.record(run, live("live-0", agent=run[0].body.context.agent))  # type: ignore[union-attr]
                code, out, _ = self.drift()
                self.assertEqual(code, 1, out)
                self.assertTrue(out.startswith("BLOCK: refund-agent"), out)
                self.assertRegex(out, f"DRIFT {what}: ")
                self.assertIn("In live-1, event 1", out)

    def test_each_version_is_compared_for_itself(self) -> None:
        self.record(live("live-1"), live("live-2", agent=replace(AGENT, version="1.5.0")))
        code, found = self.report()
        self.assertEqual((code, found["verdict"]), (1, "BLOCK"))
        self.assertEqual([(one["agent"]["version"], one["verdict"]) for one in found["compared"]],
                         [("1.4.0", "PASS"), ("1.5.0", "BLOCK")])  # fmt: skip

    def test_what_is_not_known_is_no_pass(self) -> None:
        self.record(live("live-1", agent=replace(AGENT, model=None)), live("live-2")[:-1])
        code, out, _ = self.drift()
        self.assertEqual(code, 1)
        self.assertIn("cannot be compared in full", out)
        self.assertRegex(out, "open  model: ")
        self.assertNotIn("DRIFT", out)

    def damage(self, sql: str, *values: Any) -> None:
        with contextlib.closing(sqlite3.connect(self.events)) as db, db:
            self.assertTrue(db.execute(sql, values).rowcount)

    def test_a_run_that_is_not_whole_is_never_left_out(self) -> None:
        """Nobody can say whose run it was, and that is why it counts."""
        damages = {
            "no start": "DELETE FROM events WHERE run_id = ? AND seq = 1",
            "only its end": "DELETE FROM events WHERE run_id = ? AND seq < 7",
            "a start that is no JSON": "UPDATE events SET event = '{' WHERE run_id = ? AND seq = 1",
            "a start of another shape": "UPDATE events SET event = '{}' WHERE run_id = ? AND seq = 1",
            "a later event that is no JSON": "UPDATE events SET event = '{' WHERE run_id = ? AND seq = 3",
        }
        for what, sql in damages.items():
            for others in ([live("live-1")], []):
                with self.subTest(what, others=len(others)):
                    self.events.unlink(missing_ok=True)
                    self.record(live("hurt-1"), *others)
                    self.damage(sql, "hurt-1")
                    code, out, err = self.drift()
                    self.assertEqual((code, err), (1, ""), out)
                    self.assertIn("BLOCK: 1 run is not whole", out)
                    self.assertIn("\n  hurt-1\n", out)
                    code, found = self.report()
                    self.assertEqual((code, found["verdict"], found["unknown_runs"]), (1, "BLOCK", ["hurt-1"]))
                    self.assertEqual([one["verdict"] for one in found["compared"]], ["PASS"] * len(others))

    def test_a_gap_inside_a_run_or_no_end_is_no_pass(self) -> None:
        for seq in (3, 7):
            with self.subTest(seq=seq):
                self.events.unlink(missing_ok=True)
                self.record(live("live-1"), live("live-2"))
                self.damage("DELETE FROM events WHERE run_id = ? AND seq = ?", "live-2", seq)
                code, out, _ = self.drift()
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"open +side effects: [^\n]*\n?[^\n]*live-2")

    def test_a_damaged_run_from_before_the_time_or_of_another_project_does_not_count(self) -> None:
        self.record(live("live-1"), live("old-1", hours_ago=24 * 30), live("other-1", scope=("another", "one")))
        self.damage("DELETE FROM events WHERE run_id IN ('old-1', 'other-1') AND seq = 1")
        self.assertEqual(self.drift()[0], 0)

    def test_it_says_which_runs_of_the_agent_it_did_not_compare(self) -> None:
        self.record(live("live-1"), live("old-1", hours_ago=24 * 30), live("test-1", plane=Plane.BUILD))
        self.record(*(live(f"other-{n}", scope=(ORGANIZATION, LEGACY_PROJECT)) for n in range(2)))
        code, out, err = self.drift()
        self.assertEqual(code, 0, out)
        self.assertEqual(err.splitlines(), [
            f"plotarmor: drift: note: runs of this agent under {ORGANIZATION}/{LEGACY_PROJECT}, not compared: 2. "
            f"The certificate is for {ORGANIZATION}/{PROJECT}",
            "plotarmor: drift: note: runs of this agent outside the 7 days, not compared: 1",
        ])  # fmt: skip
        code, found = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(found["not_compared"], {"other_projects": {f"{ORGANIZATION}/{LEGACY_PROJECT}": 2}, "outside_window": 1})

    def test_a_certificate_that_is_not_good_any_more_is_no_comparison(self) -> None:
        self.record(live())
        certificate.revoke(DirectoryRecords(self.directory), *SCOPE, self.assessment_id, at_ms=1, actor="ana", reason="Wrong tool.")
        code, out, _ = self.drift()
        self.assertEqual(code, 1)
        self.assertIn("has no certificate to compare with. It was revoked: Wrong tool.", out)
        next((self.directory / "records" / "Revocation").iterdir()).write_text("{}", encoding="utf-8")
        code, out, _ = self.drift()
        self.assertEqual(code, 1)
        self.assertIn("Nobody could say whether it was revoked.", out)

    def test_a_certificate_whose_evidence_is_gone_or_whose_key_is_unknown(self) -> None:
        self.record(live())
        next((self.directory / "records" / "ClaimReport").iterdir()).unlink()
        code, out, _ = self.drift()
        self.assertEqual(code, 1)
        self.assertIn("the evidence in this directory is not whole", out)
        (self.directory / "keys.json").unlink()
        code, out, _ = self.drift()
        self.assertEqual(code, 1)
        self.assertIn("Nobody we know signed one for it.", out)

    def test_a_baseline_can_be_compared_with_and_is_not_called_a_certificate(self) -> None:
        self.directory = self.folder / "baseline"
        signed_directory(self.directory, Verdict.WARN)
        self.record(live())
        code, out, _ = self.drift()
        self.assertEqual(code, 0, out)
        self.assertIn("compared with the baseline, which is no certificate,", out)

    def test_when_nothing_can_be_compared_it_is_exit_2_and_says_why(self) -> None:
        def said(why: str) -> None:
            with self.subTest(why):
                code, out, err = self.drift()
                self.assertEqual((code, out), (2, ""), err)
                self.assertTrue(err.startswith("plotarmor: drift: "), err)
                self.assertIn(why, err)
                self.assertEqual(err.count("\n"), 1, err)

        said("there is no file")
        self.events.write_text("something else", encoding="utf-8")
        said("cannot be read as an event file")
        self.assertEqual(self.events.read_text(encoding="utf-8"), "something else")
        self.events.unlink()
        self.record(live("test-1", plane=Plane.BUILD))
        said("has no production run of refund-agent in this time")
        self.record(live("old-1", hours_ago=24 * 30))
        said("choose more --days")
        self.record(live("other-1", scope=(ORGANIZATION, LEGACY_PROJECT)))
        said(f'Record them with Armor(..., organization="{ORGANIZATION}", project="{PROJECT}")')
        self.record(live("live-1"))
        with without_signatures():
            said(NOT_INSTALLED)
        next((self.directory / "records" / "UnverifiedCertificate").iterdir()).write_text("{}", encoding="utf-8")
        said("cannot be read")
        self.directory = self.folder / "nothing"
        said("holds no records")
        (self.directory / "records").mkdir(parents=True)
        said("holds no signed certificate")


if __name__ == "__main__":
    unittest.main()
