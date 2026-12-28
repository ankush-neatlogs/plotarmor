"""Checks that the overhead harness fails when a write is lost or doubled."""

from __future__ import annotations

import unittest

from measurements.overhead import WriteCountError, block_bootstrap_ci, percentile, verify_writes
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


if __name__ == "__main__":
    unittest.main()
