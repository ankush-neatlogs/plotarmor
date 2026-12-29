"""Checks that the overhead harness fails when a write is lost or doubled."""

from __future__ import annotations

import platform
import unittest
from pathlib import Path

from measurements.overhead import (
    BudgetError,
    WriteCountError,
    block_bootstrap_ci,
    percentile,
    verify_budget,
    verify_writes,
)
from measurements.overhead.budget import budget_rows
from measurements.overhead.load import _load_result


class WriteCountTest(unittest.TestCase):
    def test_equal_counts_pass(self) -> None:
        verify_writes(10, 10, label="unit")

    def test_lost_write_fails(self) -> None:
        with self.assertRaisesRegex(WriteCountError, "1 lost"):
            verify_writes(10, 9, label="unit")

    def test_doubled_write_fails(self) -> None:
        with self.assertRaisesRegex(WriteCountError, "2 doubled"):
            verify_writes(10, 12, label="unit")

    def test_load_result_uses_the_check(self) -> None:
        arguments = {
            "runs": 2,
            "latencies": [0.1, 0.2],
            "errors": 0,
            "lost_events": 0,
            "elapsed_seconds": 1.0,
            "load_start": [0.0, 0.0, 0.0],
            "load_end": [0.0, 0.0, 0.0],
            "label": "unit",
        }
        good = _load_result(requested=10, real=10, **arguments)
        self.assertEqual(good["calls_per_second"], 10.0)
        with self.assertRaises(WriteCountError):
            _load_result(requested=10, real=9, **arguments)
        with self.assertRaises(WriteCountError):
            _load_result(requested=10, real=11, **arguments)


class StatsTest(unittest.TestCase):
    def test_percentile(self) -> None:
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        self.assertEqual(percentile(values, 50), 3.0)
        self.assertEqual(percentile(values, 95), 4.8)

    def test_block_bootstrap_returns_bounds(self) -> None:
        values = [float(index % 5) for index in range(100)]
        low, high = block_bootstrap_ci(values, 10, 50, resamples=50)
        self.assertLessEqual(low, high)

    def test_mcp_added_values_keep_one_sample_per_call(self) -> None:
        from measurements.overhead import measure_mcp_adapter

        result = measure_mcp_adapter(2)
        self.assertEqual(result["added_observe"]["count"], 2)
        self.assertEqual(result["added_guard"]["count"], 2)

    def test_result_files_do_not_expose_host_identity_or_home_paths(self) -> None:
        root = Path(__file__).parents[1] / "measurements"
        host = platform.node()
        home = str(Path.home())
        for path in root.rglob("*"):
            if not path.is_file() or "results" not in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(host, text, path)
            self.assertNotIn(home, text, path)

    def test_each_measurement_budget_has_good_and_bad_oracles(self) -> None:
        for name in ("mcp", "receipts", "sqlite", "postgres", "show_list", "show_report", "rehearsal"):
            with self.subTest(name):
                verify_budget(1.0, 2.0, label=name)
                with self.assertRaisesRegex(BudgetError, "exceeds budget"):
                    verify_budget(3.0, 2.0, label=name)

        per_call = {
            name: {
                "added": {"p95_ms": 0.5},
                "added_without_read_back": {"p95_ms": 0.5},
                "read_back_alone": {"p95_ms": 0.1},
            }
            for name in (
                "read_observe",
                "write_observe",
                "write_guard",
                "write_replay",
                "write_read_back",
            )
        }
        per_run = {"added_total": {"p95_ms": 1.0}}
        memory = {"open_runs": {"bytes_per_open_run": 1024.0}}
        rows = budget_rows(per_call, per_run, memory)
        service = next(row for row in rows if "service" in row["check"])
        self.assertEqual(service["status"], "not assessed")
        for row in rows:
            if row["measured"] is not None and row["budget"] is not None:
                self.assertIn(row["status"], ("met", "not met"))


if __name__ == "__main__":
    unittest.main()
