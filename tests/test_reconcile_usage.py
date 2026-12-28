"""Offline list-price reconciliation tests with synthetic files. No network or model calls."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from measurements.reconcile_usage import main

MODEL = "synthetic/model-a"
BUDGET: dict[str, Any] = {"model": MODEL, "cap": 100.0, "in": 1.0, "out": 2.0, "max": 3_000_000}
RESERVATION = "reservation-1"
INPUT_TOKENS = 2_000_000
OUTPUT_TOKENS = 3_000_000
COST = 8.0
HOLD = 8.0


def reserve(reservation: str = RESERVATION, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "at": 1.0,
        "kind": "reserve",
        "reservation": reservation,
        "usd": HOLD,
        "request_bytes": 2_000_000,
        "budget": dict(BUDGET),
    }
    row.update(changes)
    return row


def settle(reservation: str = RESERVATION, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "at": 2.0,
        "kind": "settle",
        "reservation": reservation,
        "usd": COST,
        "known": True,
        "note": "",
        "input_tokens": INPUT_TOKENS,
        "output_tokens": OUTPUT_TOKENS,
    }
    row.update(changes)
    return row


def usage(record_id: str | None = "response-1", reservation: str | None = RESERVATION, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": record_id,
        "reservation": reservation,
        "model": MODEL,
        "input_tokens": INPUT_TOKENS,
        "output_tokens": OUTPUT_TOKENS,
    }
    row.update(changes)
    return row


class ReconcileUsageTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ledger = self.folder / "spent.jsonl"
        self.usage = self.folder / "usage.jsonl"

    def write(self, path: Path, rows: Any) -> None:
        if isinstance(rows, str):
            path.write_text(rows, encoding="utf-8")
            return
        text = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)
        path.write_text(text, encoding="utf-8")

    def run_tool(self, ledger: Any, provider: Any) -> tuple[int, dict[str, Any], str]:
        self.write(self.ledger, ledger)
        self.write(self.usage, provider)
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--ledger", str(self.ledger), "--usage", str(self.usage)])
        text = output.getvalue()
        return code, json.loads(text), text

    def codes(self, report: dict[str, Any]) -> set[str]:
        return {finding["code"] for finding in report["findings"]}

    def unknown_kinds(self, report: dict[str, Any]) -> set[str]:
        return {unknown["kind"] for unknown in report["unknowns"]}

    def test_complete_usage_matches_ledger_and_exits_zero(self) -> None:
        code, report, _ = self.run_tool([reserve(), settle()], [usage()])
        self.assertEqual(code, 0)
        self.assertIs(report["ok"], True)
        self.assertEqual(report["counts"]["matched"], 1)
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["unknowns"], [])
        self.assertIn("not a provider invoice", report["scope"])

    def test_fractional_list_prices_use_tokens_per_million(self) -> None:
        budget = {"model": MODEL, "cap": 10.0, "in": 0.15, "out": 0.60, "max": 3_000_000}
        ledger = [
            reserve(usd=1.95, request_bytes=1_000_000, budget=budget),
            settle(usd=0.00029205, input_tokens=123, output_tokens=456),
        ]
        provider = [usage(input_tokens=123, output_tokens=456)]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 0)
        self.assertIs(report["ok"], True)

    def test_empty_files_are_not_a_pass(self) -> None:
        code, report, _ = self.run_tool([], [])
        self.assertEqual(code, 1)
        self.assertIn("empty_evidence", self.codes(report))
        self.assertEqual(self.unknown_kinds(report), {"empty_evidence"})

    def test_legacy_record_is_unknown_and_fails(self) -> None:
        legacy = {"at": 0, "usd": 1.25, "known": True, "note": "old"}
        code, report, _ = self.run_tool([legacy], [])
        self.assertEqual(code, 1)
        self.assertIs(report["ok"], False)
        self.assertIn("legacy_ledger_record", self.codes(report))
        self.assertEqual(self.unknown_kinds(report), {"legacy_ledger_record"})
        self.assertEqual(report["unknowns"][0]["amount_usd"], "1.250000000000")

    def test_missing_ids_are_explicit_unknowns(self) -> None:
        cases = (
            ("missing_provider_id", [reserve(), settle()], [{key: value for key, value in usage().items() if key != "id"}]),
            (
                "missing_reservation_id",
                [reserve(), settle()],
                [{key: value for key, value in usage().items() if key != "reservation"}],
            ),
            ("missing_ledger_id", [{key: value for key, value in reserve().items() if key != "reservation"}], []),
        )
        for expected, ledger, provider in cases:
            with self.subTest(expected):
                code, report, _ = self.run_tool(ledger, provider)
                self.assertEqual(code, 1)
                self.assertIn(expected, self.codes(report))
                self.assertIn(expected, self.unknown_kinds(report))
                self.assertEqual(report["counts"]["matched"], 0)

    def test_duplicate_records_fail(self) -> None:
        cases = (
            ("duplicate_provider_id", [reserve(), settle()], [usage(), usage()]),
            (
                "duplicate_ledger_settlement",
                [reserve(), settle(), settle()],
                [usage()],
            ),
            (
                "duplicate_ledger_reserve",
                [reserve(), reserve(), settle()],
                [usage()],
            ),
        )
        for expected, ledger, provider in cases:
            with self.subTest(expected):
                code, report, _ = self.run_tool(ledger, provider)
                self.assertEqual(code, 1)
                self.assertIn(expected, self.codes(report))

    def test_unmatched_records_fail(self) -> None:
        code, report, _ = self.run_tool(
            [reserve(), settle()],
            [usage("response-2", "reservation-2")],
        )
        self.assertEqual(code, 1)
        self.assertIn("unmatched_provider_record", self.codes(report))
        self.assertIn("unmatched_settlement", self.codes(report))

        code, report, _ = self.run_tool([reserve()], [usage()])
        self.assertEqual(code, 1)
        self.assertIn("open_reservation", self.codes(report))
        self.assertIn("unmatched_provider_record", self.codes(report))

    def test_mismatched_model_usage_and_cost_fail(self) -> None:
        cases = (
            ("model_mismatch", [reserve(), settle()], [usage(model="synthetic/model-b")]),
            ("usage_mismatch", [reserve(), settle()], [usage(input_tokens=1_000_000)]),
            ("cost_mismatch", [reserve(), settle()], [usage(input_tokens=1_000_000)]),
            ("settlement_cost_mismatch", [reserve(), settle(usd=9.0)], [usage()]),
            ("reserve_cost_mismatch", [reserve(usd=9.0), settle()], [usage()]),
        )
        for expected, ledger, provider in cases:
            with self.subTest(expected):
                code, report, _ = self.run_tool(ledger, provider)
                self.assertEqual(code, 1)
                self.assertIn(expected, self.codes(report))

    def test_mismatched_budget_between_reserves_fails(self) -> None:
        other_budget = {**BUDGET, "cap": 200.0}
        ledger = [reserve("reservation-1"), settle("reservation-1")]
        ledger += [reserve("reservation-2", budget=other_budget), settle("reservation-2")]
        provider = [usage("response-1", "reservation-1"), usage("response-2", "reservation-2")]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 1)
        self.assertIn("budget_mismatch", self.codes(report))

    def test_open_reservation_is_explicit_unknown(self) -> None:
        code, report, _ = self.run_tool([reserve()], [])
        self.assertEqual(code, 1)
        self.assertIn("open_reservation", self.codes(report))
        self.assertEqual(self.unknown_kinds(report), {"open_reservation"})
        self.assertEqual(report["unknowns"][0]["reserved_usd"], "8.000000000000")
        self.assertEqual(report["counts"]["open_reservations"], 1)

    def test_unknown_settlement_is_explicit_unknown_even_with_provider_usage(self) -> None:
        ledger = [reserve(), settle(known=False, note="HTTP 502", usd=HOLD)]
        del ledger[1]["input_tokens"]
        del ledger[1]["output_tokens"]
        code, report, _ = self.run_tool(ledger, [usage()])
        self.assertEqual(code, 1)
        self.assertIn("unknown_settlement", self.codes(report))
        self.assertEqual(self.unknown_kinds(report), {"unknown_settlement"})
        self.assertEqual(report["counts"]["matched"], 0)

    def test_invalid_units_and_numbers_fail_closed(self) -> None:
        provider_cases = (
            ("bool token", usage(input_tokens=True)),
            ("negative token", usage(output_tokens=-1)),
            ("fractional token", usage(input_tokens=1.5)),
            ("string token", usage(input_tokens="2")),
            ("missing token", {key: value for key, value in usage().items() if key != "output_tokens"}),
            ("extra field", usage(cost=8.0)),
            ("empty model", usage(model="")),
        )
        for name, row in provider_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool([reserve(), settle()], [row])
                self.assertEqual(code, 1)
                self.assertIn("invalid_provider_record", self.codes(report))

        bad_ledger = {"at": 0, "usd": float("nan"), "known": True, "note": "old"}
        with self.subTest("non-finite ledger usd"):
            self.write(self.ledger, "")
            self.ledger.write_text(json.dumps(bad_ledger) + "\n", encoding="utf-8")
            self.write(self.usage, [])
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(["--ledger", str(self.ledger), "--usage", str(self.usage)])
            report = json.loads(output.getvalue())
            self.assertEqual(code, 1)
            self.assertIn("invalid_ledger_record", self.codes(report))

        ledger_cases = (
            ("negative budget price", [reserve(budget={**BUDGET, "in": -1.0})]),
            ("zero max output", [reserve(budget={**BUDGET, "max": 0})]),
            ("string budget price", [reserve(budget={**BUDGET, "out": "2.0"})]),
            ("non-boolean known", [reserve(), settle(known="true")]),
            ("negative settle usd", [reserve(), settle(usd=-1.0)]),
            ("unknown kind", [{"kind": "refund", "usd": 1.0}]),
        )
        for name, ledger in ledger_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool(ledger, [])
                self.assertEqual(code, 1)
                self.assertIn("invalid_ledger_record", self.codes(report))

    def test_malformed_json_and_files_fail_closed(self) -> None:
        code, report, _ = self.run_tool('{"at":0,"usd":NaN,"known":true,"note":"x"}\n', [])
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_record", self.codes(report))

        code, report, _ = self.run_tool([reserve(), settle()], '{"id":"a","id":"b"}\n')
        self.assertEqual(code, 1)
        self.assertIn("invalid_provider_record", self.codes(report))

        code, report, _ = self.run_tool("not json\n", [])
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_record", self.codes(report))

        self.write(self.usage, [])
        self.ledger.write_text(json.dumps(reserve()), encoding="utf-8")  # no trailing newline
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--ledger", str(self.ledger), "--usage", str(self.usage)])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_file", self.codes(report))

        missing = self.folder / "missing.jsonl"
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--ledger", str(missing), "--usage", str(self.usage)])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_file", self.codes(report))

    def test_deterministic_read_only_and_module_exit_code(self) -> None:
        ledger = [
            {"at": 0, "usd": 1.25, "known": True, "note": "old"},
            reserve(),
            settle(usd=9.0),
        ]
        provider = [usage(model="synthetic/model-b")]
        self.write(self.ledger, ledger)
        self.write(self.usage, provider)

        def snapshot() -> dict[str, tuple[str, int]]:
            return {
                path.name: (path.read_text(encoding="utf-8"), path.stat().st_mtime_ns)
                for path in sorted(self.folder.iterdir())
            }

        def run_current() -> tuple[int, dict[str, Any], str]:
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(["--ledger", str(self.ledger), "--usage", str(self.usage)])
            text = output.getvalue()
            return code, json.loads(text), text

        before = snapshot()
        first = run_current()
        after_first = snapshot()
        second = run_current()
        after_second = snapshot()
        self.assertEqual(first, second)
        self.assertEqual(first[0], 1)
        self.assertEqual(after_first, before)
        self.assertEqual(after_second, before)
        self.assertEqual(set(before), {"spent.jsonl", "usage.jsonl"})

        root = Path(__file__).resolve().parents[1]
        done = subprocess.run(
            [sys.executable, "-m", "measurements.reconcile_usage", "--ledger", str(self.ledger), "--usage", str(self.usage)],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout), first[1])


if __name__ == "__main__":
    unittest.main()
