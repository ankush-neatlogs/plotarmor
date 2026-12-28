"""Checks that the overhead harness fails when a write is lost or doubled."""

from __future__ import annotations

import unittest

from measurements.overhead import WriteCountError, block_bootstrap_ci, percentile, verify_writes


class WriteCountTest(unittest.TestCase):
    def test_equal_counts_pass(self) -> None:
        verify_writes(10, 10, label="unit")

    def test_lost_write_fails(self) -> None:
        with self.assertRaisesRegex(WriteCountError, "1 lost"):
            verify_writes(10, 9, label="unit")

    def test_doubled_write_fails(self) -> None:
        with self.assertRaisesRegex(WriteCountError, "2 doubled"):
            verify_writes(10, 12, label="unit")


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
