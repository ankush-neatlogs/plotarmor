"""Drift over the repeats of one agent on one scenario (SCN-054)."""

from __future__ import annotations

import unittest

from plotarmor.stats import MINIMUM_REPEATS, NotEnoughData, PathDrift, RefusalReason, SpreadSummary, drift, path_drift

SAME = [("write ok", "look ok")] * 5
ONE_OFF = [*SAME[:4], ("write error timeout", "look ok", "write ok")]


class Paths(unittest.TestCase):
    def test_repeats_that_take_one_path_do_not_drift(self) -> None:
        found = path_drift(SAME)
        assert isinstance(found, PathDrift)
        self.assertEqual((found.repeats, found.distinct, found.pairs, found.pairs_that_differ, found.share), (5, 1, 10, 0, 0.0))
        self.assertEqual((found.most_common, found.most_common_count), (("write ok", "look ok"), 5))

    def test_one_repeat_on_another_path_differs_from_each_of_the_others(self) -> None:
        found = path_drift(ONE_OFF)
        assert isinstance(found, PathDrift)
        self.assertEqual((found.distinct, found.pairs_that_differ, found.share), (2, 4, 0.4))
        self.assertEqual(found.most_common_count, 4)
        every = path_drift([(f"step {repeat}",) for repeat in range(10)])
        assert isinstance(every, PathDrift)
        self.assertEqual((every.distinct, every.pairs, every.share), (10, 45, 1.0))

    def test_the_order_of_the_repeats_does_not_change_the_count(self) -> None:
        self.assertEqual(path_drift(ONE_OFF), path_drift(ONE_OFF[::-1]))
        tie = [("a",), ("b",), ("a",), ("b",), ("c",)]
        first = path_drift(tie)
        assert isinstance(first, PathDrift)
        self.assertEqual((first.most_common, first.most_common_count, first.pairs_that_differ), (("a",), 2, 8))

    def test_fewer_than_five_repeats_show_nothing(self) -> None:
        self.assertEqual(MINIMUM_REPEATS, 5)
        for paths, reason, needed in (([], "no_runs", 5), (SAME[:1], "one_run", 4), (SAME[:4], "too_few_runs", 1)):
            found = path_drift(paths)
            assert isinstance(found, NotEnoughData)
            self.assertFalse(found)
            self.assertEqual((found.reason.value, found.number_needed, found.available), (reason, needed, len(paths)))


class PathCostAndTime(unittest.TestCase):
    def test_cost_and_time_are_given_from_the_least_to_the_greatest_repeat(self) -> None:
        found = drift(ONE_OFF, [100, 100, 100, 100, 160], [20, 21, 19, 20, 40])
        self.assertEqual(found.repeats, 5)
        assert isinstance(found.cost, SpreadSummary) and isinstance(found.latency, SpreadSummary)
        self.assertEqual((found.cost.lower_quantile, found.cost.median, found.cost.upper_quantile, found.cost.relative_spread), (100, 100, 160, 0.6))
        self.assertEqual((found.latency.lower_quantile, found.latency.median, found.latency.upper_quantile), (19, 20, 40))
        self.assertAlmostEqual(found.latency.relative_spread or 0, 21 / 20)
        calm = drift(SAME, [100] * 5, [20] * 5)
        assert isinstance(calm.cost, SpreadSummary) and isinstance(calm.path, PathDrift)
        self.assertEqual((calm.path.share, calm.cost.relative_spread), (0.0, 0.0))

    def test_an_unknown_cost_leaves_out_the_cost_and_nothing_else(self) -> None:
        found = drift(SAME, [100, None, 100, 100, 100], [20] * 5)
        assert isinstance(found.cost, NotEnoughData)
        self.assertIs(found.cost.reason, RefusalReason.UNKNOWN_VALUES)
        self.assertIn("The cost of 1 of 5 repeats is unknown", found.cost.detail)
        self.assertIsInstance(found.path, PathDrift)
        self.assertIsInstance(found.latency, SpreadSummary)

    def test_too_few_repeats_refuse_every_measure(self) -> None:
        found = drift(SAME[:3], [1, 2, 3], [1, 2, 3])
        for part in (found.path, found.cost, found.latency):
            assert isinstance(part, NotEnoughData)
            self.assertEqual((part.reason, part.number_needed), (RefusalReason.TOO_FEW_RUNS, 2))
        with self.assertRaises(ValueError):
            drift(SAME, [1] * 4, [1] * 5)


if __name__ == "__main__":
    unittest.main()
