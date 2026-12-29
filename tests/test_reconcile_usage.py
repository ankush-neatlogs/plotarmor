"""Offline list-price reconciliation tests with synthetic files. No network or model calls."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

from measurements import ledgers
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

    def test_missing_usage_file_is_not_a_pass(self) -> None:
        self.write(self.ledger, [reserve(), settle()])
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--ledger", str(self.ledger), "--usage", str(self.usage)])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("invalid_usage_file", self.codes(report))
        with self.assertRaisesRegex(ledgers.LedgerEvidenceError, "invalid_usage_file"):
            ledgers.require_reconciled(self.ledger, self.usage)

    def test_open_or_unknown_reservation_blocks_report_evidence(self) -> None:
        self.write(self.ledger, [reserve()])
        self.write(self.usage, [])
        with self.assertRaisesRegex(ledgers.LedgerEvidenceError, "open_reservation"):
            ledgers.require_reconciled(self.ledger, self.usage)
        unknown = settle(known=False, usd=HOLD)
        unknown.pop("input_tokens")
        unknown.pop("output_tokens")
        self.write(self.ledger, [reserve(), unknown])
        with self.assertRaisesRegex(ledgers.LedgerEvidenceError, "unknown_settlement"):
            ledgers.require_reconciled(self.ledger, self.usage)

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

    def test_legacy_tiny_debit_is_not_rounded_to_zero(self) -> None:
        code, report, _ = self.run_tool([{"at": 0, "usd": 1e-13, "known": True, "note": "old"}], [])
        self.assertEqual(code, 1)
        amount = report["unknowns"][0]["amount_usd"]
        self.assertNotEqual(Decimal(amount), 0)
        self.assertEqual(Decimal(amount), Decimal("1e-13"))

    def test_legacy_debit_below_float_resolution_is_not_shown_as_zero(self) -> None:
        code, report, _ = self.run_tool('{"at":0,"usd":1e-400,"known":true,"note":"old"}\n', [])
        self.assertEqual(code, 1)
        amount = report["unknowns"][0]["amount_usd"]
        self.assertNotEqual(Decimal(amount), 0)
        self.assertEqual(Decimal(amount), Decimal("1e-400"))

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

    def test_whitespace_ids_are_missing_ids_on_both_sides(self) -> None:
        provider_cases = (
            ("provider id", [reserve(), settle()], [usage(record_id=" response-1 ")], "missing_provider_id"),
            ("provider reservation", [reserve(), settle()], [usage(reservation=" reservation-1 ")], "missing_reservation_id"),
            ("provider reservation tab", [reserve(), settle()], [usage(reservation="\t")], "missing_reservation_id"),
        )
        for name, ledger, provider, expected in provider_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool(ledger, provider)
                self.assertEqual(code, 1)
                self.assertIn(expected, self.codes(report))
                self.assertIn(expected, self.unknown_kinds(report))
                self.assertEqual(report["counts"]["matched"], 0)

        ledger_cases = (
            ("reserve surrounding spaces", [reserve(reservation=" reservation-1 ")], []),
            ("reserve whitespace only", [reserve(reservation="   ")], []),
            ("reserve tab only", [reserve(reservation="\t")], []),
            ("reserve missing", [{key: value for key, value in reserve().items() if key != "reservation"}], []),
            ("reserve non-string", [reserve(reservation=123)], []),
            ("settle surrounding spaces", [reserve(), settle(reservation=" reservation-1 ")], [usage()]),
            ("settle whitespace only", [reserve(), settle(reservation="   ")], []),
            ("settle missing", [reserve(), {key: value for key, value in settle().items() if key != "reservation"}], []),
            ("settle non-string", [reserve(), settle(reservation=123)], []),
        )
        for name, ledger, provider in ledger_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool(ledger, provider)
                self.assertEqual(code, 1)
                self.assertIn("missing_ledger_id", self.codes(report))
                self.assertIn("missing_ledger_id", self.unknown_kinds(report))
                self.assertEqual(report["counts"]["matched"], 0)
                finding = next(item for item in report["findings"] if item["code"] == "missing_ledger_id")
                self.assertEqual(finding["source"], "ledger")
                unknown = next(item for item in report["unknowns"] if item["kind"] == "missing_ledger_id")
                self.assertEqual(unknown["field"], "reservation")

    def test_oversized_json_integers_fail_closed_on_both_sides(self) -> None:
        def raw_lines(rows: list[dict[str, Any]], digits: int = 5000, sign: str = "") -> str:
            return "".join(
                json.dumps(row, separators=(",", ":")).replace('"__HUGE__"', sign + "9" * digits) + "\n"
                for row in rows
            )

        provider_cases = (
            ("input_tokens 5000 digits", usage(input_tokens="__HUGE__"), 5000, ""),
            ("output_tokens 5000 digits", usage(output_tokens="__HUGE__"), 5000, ""),
            ("input_tokens 4301 digits", usage(input_tokens="__HUGE__"), 4301, ""),
            ("output_tokens negative", usage(output_tokens="__HUGE__"), 5000, "-"),
        )
        for name, row, digits, sign in provider_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool([reserve(), settle()], raw_lines([row], digits, sign))
                self.assertEqual(code, 1)
                self.assertIn("invalid_provider_record", self.codes(report))
                self.assertEqual(report["counts"]["matched"], 0)

        ledger_cases = (
            ("reserve usd", [reserve(usd="__HUGE__")]),
            ("reserve request_bytes", [reserve(request_bytes="__HUGE__")]),
            ("reserve at", [reserve(at="__HUGE__")]),
            ("reserve budget max", [reserve(budget={**BUDGET, "max": "__HUGE__"})]),
            ("settle usd", [reserve(), settle(usd="__HUGE__")]),
            ("settle input_tokens", [reserve(), settle(input_tokens="__HUGE__")]),
            ("settle output_tokens", [reserve(), settle(output_tokens="__HUGE__")]),
        )
        for name, rows in ledger_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool(raw_lines(rows), [])
                self.assertEqual(code, 1)
                self.assertIn("invalid_ledger_record", self.codes(report))
                self.assertEqual(report["counts"]["matched"], 0)

        with self.subTest("negative ledger integer"):
            code, report, _ = self.run_tool(raw_lines([reserve(usd="__HUGE__")], 4301, "-"), [])
            self.assertEqual(code, 1)
            self.assertIn("invalid_ledger_record", self.codes(report))

    def test_deep_json_and_recursion_error_fail_closed(self) -> None:
        code, report, _ = self.run_tool([reserve(), settle()], "[" * 10000 + "]" * 10000 + "\n")
        self.assertEqual(code, 1)
        self.assertIn("invalid_provider_record", self.codes(report))

        self.write(self.ledger, [reserve(), settle()])
        self.write(self.usage, [usage()])
        with patch("measurements.reconcile_usage.json.loads", side_effect=RecursionError("maximum recursion depth exceeded")):
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(["--ledger", str(self.ledger), "--usage", str(self.usage)])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_record", self.codes(report))
        self.assertIn("invalid_provider_record", self.codes(report))

    def test_invalid_unicode_field_produces_encodable_report(self) -> None:
        code, report, text = self.run_tool([reserve(), settle()], '{"\\ud800":0}\n')
        self.assertEqual(code, 1)
        self.assertIn("invalid_provider_record", self.codes(report))
        self.assertNotIn("\ud800", text)
        text.encode("utf-8")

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

    def test_budget_with_extra_field_fails_like_ledger(self) -> None:
        budget = {**BUDGET, "currency": "EUR"}
        code, report, _ = self.run_tool([reserve(budget=budget), settle()], [usage()])
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_record", self.codes(report))
        self.assertEqual(report["counts"]["matched"], 0)

    def test_vertical_tab_does_not_split_ledger_lines(self) -> None:
        text = "".join(
            json.dumps(row, separators=(",", ":")) + "\n" for row in (reserve(), settle())
        ).replace("\n", "\x0b", 1)
        code, report, _ = self.run_tool(text, [usage()])
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_record", self.codes(report))
        self.assertEqual(report["counts"]["matched"], 0)

    def test_raw_carriage_return_does_not_split_records(self) -> None:
        ledger_text = "".join(
            json.dumps(row, separators=(",", ":")) + "\n" for row in (reserve(), settle())
        )
        with self.subTest("ledger raw CR separator"):
            broken = ledger_text.replace("\n", "\r", 1)
            code, report, _ = self.run_tool(broken, [usage()])
            self.assertEqual(code, 1)
            self.assertIn("invalid_ledger_record", self.codes(report))
            self.assertEqual(report["counts"]["matched"], 0)

        ledger = [reserve("r1"), settle("r1"), reserve("r2"), settle("r2")]
        provider = [usage("response-1", "r1"), usage("response-2", "r2")]
        provider_text = "".join(
            json.dumps(row, separators=(",", ":")) + "\n" for row in provider
        )
        with self.subTest("usage raw CR separator"):
            broken = provider_text.replace("\n", "\r", 1)
            code, report, _ = self.run_tool(ledger, broken)
            self.assertEqual(code, 1)
            self.assertIn("invalid_provider_record", self.codes(report))
            self.assertEqual(report["counts"]["matched"], 0)

    def test_bare_trailing_carriage_return_is_not_a_newline(self) -> None:
        ledger_text = "".join(
            json.dumps(row, separators=(",", ":")) + "\n" for row in (reserve(), settle())
        )
        provider_text = json.dumps(usage(), separators=(",", ":")) + "\n"
        with self.subTest("ledger ends with bare CR"):
            broken = ledger_text[:-1] + "\r"
            code, report, _ = self.run_tool(broken, [usage()])
            self.assertEqual(code, 1)
            self.assertIn("invalid_ledger_file", self.codes(report))
            self.assertEqual(report["counts"]["matched"], 0)
        with self.subTest("usage ends with bare CR"):
            broken = provider_text[:-1] + "\r"
            code, report, _ = self.run_tool([reserve(), settle()], broken)
            self.assertEqual(code, 1)
            self.assertIn("invalid_usage_file", self.codes(report))
            self.assertEqual(report["counts"]["matched"], 0)

    def test_lf_and_valid_crlf_jsonl_are_accepted(self) -> None:
        ledger_rows = [reserve(), settle()]
        provider_rows = [usage()]
        with self.subTest("LF for both files"):
            code, report, _ = self.run_tool(ledger_rows, provider_rows)
            self.assertEqual(code, 0)
            self.assertIs(report["ok"], True)
            self.assertEqual(report["counts"]["matched"], 1)
        ledger_crlf = "".join(
            json.dumps(row, separators=(",", ":")) + "\r\n" for row in ledger_rows
        )
        provider_crlf = "".join(
            json.dumps(row, separators=(",", ":")) + "\r\n" for row in provider_rows
        )
        with self.subTest("CRLF for both files"):
            code, report, _ = self.run_tool(ledger_crlf, provider_crlf)
            self.assertEqual(code, 0)
            self.assertIs(report["ok"], True)
            self.assertEqual(report["counts"]["matched"], 1)

    def test_cost_outside_finite_range_fails_closed(self) -> None:
        budget = {**BUDGET, "in": sys.float_info.max}
        ledger = [reserve(request_bytes=1_000_000, budget=budget)]
        code, report, _ = self.run_tool(ledger, [])
        self.assertEqual(code, 1)
        self.assertIn("invalid_ledger_record", self.codes(report))
        self.assertEqual(report["counts"]["matched"], 0)

    def test_writer_rounded_float_costs_still_match(self) -> None:
        budget = {"model": MODEL, "cap": 10.0, "in": 0.12345678901234567, "out": 0.9876543210987654, "max": 888_888}
        cost = 1.0013707397283962
        ledger = [
            reserve(usd=cost, request_bytes=999_999, budget=budget),
            settle(usd=cost, input_tokens=999_999, output_tokens=888_888),
        ]
        provider = [usage(input_tokens=999_999, output_tokens=888_888)]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 0)
        self.assertIs(report["ok"], True)
        self.assertEqual(report["counts"]["matched"], 1)

    def test_raw_precision_caps_are_compared_exactly(self) -> None:
        def reserve_raw(reservation: str, cap: str) -> str:
            budget = '{"model":"synthetic/model-a","cap":' + cap + ',"in":1.0,"out":2.0,"max":3000000}'
            return (
                '{"at":1.0,"kind":"reserve","reservation":"' + reservation
                + '","usd":8.0,"request_bytes":2000000,"budget":' + budget + "}"
            )

        def settle_raw(reservation: str) -> str:
            return (
                '{"at":2.0,"kind":"settle","reservation":"' + reservation
                + '","usd":8.0,"known":true,"note":"","input_tokens":2000000,"output_tokens":3000000}'
            )

        provider = [usage("response-1", "r1"), usage("response-2", "r2")]
        with self.subTest("exact decimal cap at the limit passes"):
            ledger = "\n".join(
                [reserve_raw("r1", "16.0"), settle_raw("r1"), reserve_raw("r2", "16.0"), settle_raw("r2")]
            ) + "\n"
            code, report, _ = self.run_tool(ledger, provider)
            self.assertEqual(code, 0)
            self.assertIs(report["ok"], True)
            self.assertEqual(report["counts"]["matched"], 2)

        with self.subTest("cap below 16 at decimal precision exceeds on two 8 settlements"):
            ledger = "\n".join(
                [
                    reserve_raw("r1", "15.9999999999999999"),
                    settle_raw("r1"),
                    reserve_raw("r2", "15.9999999999999999"),
                    settle_raw("r2"),
                ]
            ) + "\n"
            code, report, _ = self.run_tool(ledger, provider)
            self.assertEqual(code, 1)
            self.assertIs(report["ok"], False)
            self.assertIn("cap_exceeded", self.codes(report))
            self.assertNotIn("budget_mismatch", self.codes(report))
            self.assertEqual(report["counts"]["matched"], 2)

        with self.subTest("distinct cap precisions give budget mismatch and excess"):
            ledger = "\n".join(
                [
                    reserve_raw("r1", "15.9999999999999999"),
                    settle_raw("r1"),
                    reserve_raw("r2", "16.0"),
                    settle_raw("r2"),
                ]
            ) + "\n"
            code, report, _ = self.run_tool(ledger, provider)
            self.assertEqual(code, 1)
            self.assertIn("budget_mismatch", self.codes(report))
            self.assertIn("cap_exceeded", self.codes(report))

    def test_raw_precision_in_reserve_and_settle_amounts_is_not_lost(self) -> None:
        reserve_line = json.dumps(reserve(), separators=(",", ":")).replace('"usd":8.0', '"usd":8.0000000000000001', 1)
        settle_line = json.dumps(settle(), separators=(",", ":")).replace('"usd":8.0', '"usd":8.0000000000000001', 1)
        with self.subTest("reserve usd"):
            ledger = reserve_line + "\n" + json.dumps(settle(), separators=(",", ":")) + "\n"
            code, report, _ = self.run_tool(ledger, [usage()])
            self.assertEqual(code, 1)
            self.assertIn("reserve_cost_mismatch", self.codes(report))
        with self.subTest("settle usd"):
            ledger = json.dumps(reserve(), separators=(",", ":")) + "\n" + settle_line + "\n"
            code, report, _ = self.run_tool(ledger, [usage()])
            self.assertEqual(code, 1)
            self.assertIn("settlement_cost_mismatch", self.codes(report))
            self.assertIn("settlement_above_reserved", self.codes(report))

    def test_raw_precision_budget_price_is_not_lost(self) -> None:
        def ledger_text(price_in: str) -> str:
            rows = [
                '{"at":1.0,"kind":"reserve","reservation":"r1","usd":0.0,"request_bytes":0,"budget":{"model":"synthetic/model-a","cap":1.0,"in":' + price_in + ',"out":0.0,"max":1}}\n',
                '{"at":2.0,"kind":"settle","reservation":"r1","usd":0.0,"known":true,"note":"","input_tokens":0,"output_tokens":0}\n',
                '{"at":1.0,"kind":"reserve","reservation":"r2","usd":0.0,"request_bytes":0,"budget":{"model":"synthetic/model-a","cap":1.0,"in":1.0,"out":0.0,"max":1}}\n',
                '{"at":2.0,"kind":"settle","reservation":"r2","usd":0.0,"known":true,"note":"","input_tokens":0,"output_tokens":0}\n',
            ]
            return "".join(rows)

        provider = [
            usage("response-1", "r1", input_tokens=0, output_tokens=0),
            usage("response-2", "r2", input_tokens=0, output_tokens=0),
        ]
        code, report, _ = self.run_tool(ledger_text("1.0000000000000001"), provider)
        self.assertEqual(code, 1)
        self.assertIn("budget_mismatch", self.codes(report))

    def test_raw_precision_legacy_debit_counts_toward_cap(self) -> None:
        rows = [
            '{"at":0,"usd":1.0000000000000001,"known":true,"note":"old"}\n',
            '{"at":1.0,"kind":"reserve","reservation":"r1","usd":0.0,"request_bytes":0,"budget":{"model":"synthetic/model-a","cap":1.0,"in":1.0,"out":0.0,"max":1}}\n',
            '{"at":2.0,"kind":"settle","reservation":"r1","usd":0.0,"known":true,"note":"","input_tokens":0,"output_tokens":0}\n',
        ]
        provider = [usage("response-1", "r1", input_tokens=0, output_tokens=0)]
        code, report, _ = self.run_tool("".join(rows), provider)
        self.assertEqual(code, 1)
        self.assertIn("legacy_ledger_record", self.codes(report))
        self.assertIn("cap_exceeded", self.codes(report))

    def test_out_of_bound_decimal_digits_and_exponents_fail_closed(self) -> None:
        cases = (
            ("tiny exponent", '{"at":0,"usd":1e-1000000000,"known":true,"note":"old"}\n'),
            ("huge exponent", '{"at":0,"usd":1e1000000000,"known":true,"note":"old"}\n'),
            ("above finite range", '{"at":0,"usd":1e400,"known":true,"note":"old"}\n'),
            ("long decimal", '{"at":0,"usd":0.' + "0" * 1500 + '1,"known":true,"note":"old"}\n'),
        )
        for name, ledger in cases:
            with self.subTest(name):
                code, report, _ = self.run_tool(ledger, [])
                self.assertEqual(code, 1)
                self.assertIn("invalid_ledger_record", self.codes(report))

        provider = '{"id":"response-1","reservation":"r1","model":"synthetic/model-a","input_tokens":1e1000000000,"output_tokens":0}\n'
        code, report, _ = self.run_tool("", provider)
        self.assertEqual(code, 1)
        self.assertIn("invalid_provider_record", self.codes(report))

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
            ("blank model", usage(model="   ")),
            ("null model", usage(model=None)),
        )
        for name, row in provider_cases:
            with self.subTest(name):
                code, report, _ = self.run_tool([reserve(), settle()], [row])
                self.assertEqual(code, 1)
                expected = "unresolved_provider_identity" if "model" in name else "invalid_provider_record"
                self.assertIn(expected, self.codes(report))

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

    def test_over_cap_settlement_with_matched_usage_fails(self) -> None:
        budget = {"model": MODEL, "cap": 1.0, "in": 1.0, "out": 2.0, "max": 250_000}
        ledger = [
            reserve("r1", usd=0.6, request_bytes=100_000, budget=budget),
            settle("r1", usd=2.0, input_tokens=500_000, output_tokens=750_000),
        ]
        provider = [usage("response-1", "r1", input_tokens=500_000, output_tokens=750_000)]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 1)
        self.assertIs(report["ok"], False)
        self.assertIn("cap_exceeded", self.codes(report))
        self.assertIn("settlement_above_reserved", self.codes(report))
        self.assertEqual(report["counts"]["matched"], 1)

    def test_settlement_above_reserved_maximum_under_cap_fails(self) -> None:
        budget = {"model": MODEL, "cap": 10.0, "in": 1.0, "out": 2.0, "max": 250_000}
        ledger = [
            reserve("r1", usd=0.6, request_bytes=100_000, budget=budget),
            settle("r1", usd=2.0, input_tokens=500_000, output_tokens=750_000),
        ]
        provider = [usage("response-1", "r1", input_tokens=500_000, output_tokens=750_000)]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 1)
        self.assertIn("settlement_above_reserved", self.codes(report))
        self.assertNotIn("cap_exceeded", self.codes(report))
        self.assertEqual(report["counts"]["matched"], 1)

    def test_exact_fractional_amounts_at_the_cap_pass(self) -> None:
        budget = {"model": MODEL, "cap": 0.3, "in": 0.1, "out": 0.0, "max": 1}
        ledger: list[dict[str, Any]] = []
        provider: list[dict[str, Any]] = []
        for index in range(1, 4):
            reservation = f"r{index}"
            ledger += [
                reserve(reservation, usd=0.1, request_bytes=1_000_000, budget=budget),
                settle(reservation, usd=0.1, input_tokens=1_000_000, output_tokens=0),
            ]
            provider.append(usage(f"response-{index}", reservation, input_tokens=1_000_000, output_tokens=0))
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 0)
        self.assertIs(report["ok"], True)
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["counts"]["matched"], 3)

    def test_outstanding_holds_exceeding_cap_fail(self) -> None:
        budget = {"model": MODEL, "cap": 1.0, "in": 1.0, "out": 2.0, "max": 250_000}
        ledger = [
            reserve("r1", usd=0.6, request_bytes=100_000, budget=budget),
            reserve("r2", usd=0.6, request_bytes=100_000, budget=budget),
            settle("r1", usd=0.6, input_tokens=600_000, output_tokens=0),
            settle("r2", usd=0.6, input_tokens=600_000, output_tokens=0),
        ]
        provider = [
            usage("response-1", "r1", input_tokens=600_000, output_tokens=0),
            usage("response-2", "r2", input_tokens=600_000, output_tokens=0),
        ]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 1)
        self.assertIn("cap_exceeded", self.codes(report))

    def test_prior_legacy_debit_counts_toward_cap(self) -> None:
        budget = {"model": MODEL, "cap": 1.0, "in": 1.0, "out": 2.0, "max": 250_000}
        ledger = [
            {"at": 0, "usd": 0.5, "known": True, "note": "old"},
            reserve("r1", usd=0.6, request_bytes=100_000, budget=budget),
            settle("r1", usd=0.6, input_tokens=600_000, output_tokens=0),
        ]
        provider = [usage("response-1", "r1", input_tokens=600_000, output_tokens=0)]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 1)
        self.assertIn("cap_exceeded", self.codes(report))
        self.assertIn("legacy_ledger_record", self.codes(report))

    def test_excess_settlement_debit_is_not_lost_from_cap_accounting(self) -> None:
        budget = {"model": MODEL, "cap": 3.0, "in": 1.0, "out": 2.0, "max": 250_000}
        ledger = [
            reserve("r1", usd=0.6, request_bytes=100_000, budget=budget),
            settle("r1", usd=2.0, input_tokens=500_000, output_tokens=750_000),
            reserve("r2", usd=1.1, request_bytes=600_000, budget=budget),
            settle("r2", usd=1.1, input_tokens=600_000, output_tokens=250_000),
        ]
        provider = [
            usage("response-1", "r1", input_tokens=500_000, output_tokens=750_000),
            usage("response-2", "r2", input_tokens=600_000, output_tokens=250_000),
        ]
        code, report, _ = self.run_tool(ledger, provider)
        self.assertEqual(code, 1)
        self.assertIn("settlement_above_reserved", self.codes(report))
        self.assertIn("cap_exceeded", self.codes(report))

    def test_unresolved_provider_identity_is_not_assessed(self) -> None:
        provider = {key: value for key, value in usage().items() if key != "model"}
        code, report, _ = self.run_tool([reserve(), settle()], [provider])
        self.assertEqual(code, 1)
        self.assertIn("unresolved_provider_identity", self.codes(report))
        self.assertIn("unresolved_provider_identity", self.unknown_kinds(report))
        self.assertEqual(report["counts"]["matched"], 0)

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
