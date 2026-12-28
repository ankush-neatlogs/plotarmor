import itertools
import math
import random
import unittest

from plotarmor.stats import (
    EXACT_SIGN_FLIP_SCENARIOS,
    SIGN_FLIP_DRAWS,
    SIGN_FLIP_SEED,
    Comparison,
    Measurement,
    NotEnoughData,
    RefusalReason,
    by_agent,
    paired_difference,
    paired_disagreement_change,
    paired_ratio,
    paired_variance_change,
)
from tests.stats_support import HARM, NO_HARM, runs

# The 97.5% point of Student's t with 5 degrees of freedom, from any table.
T_5 = 2.570581836


def differences(values: list[float]) -> Comparison | NotEnoughData:
    return paired_difference(runs([[0.0]] * len(values)), runs([[value] for value in values]))


def plain_t_half_width(values: list[float], t: float) -> float:
    mean = math.fsum(values) / len(values)
    variance = math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1)
    return t * math.sqrt(variance / len(values))


class ScenarioIsTheUnitTest(unittest.TestCase):
    def test_estimate_and_interval_come_from_one_value_for_each_scenario(self) -> None:
        values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
        result = differences(values)
        assert isinstance(result, Comparison)
        self.assertEqual((result.estimate, result.baseline, result.candidate), (3.5, 0.0, 3.5))
        self.assertEqual((result.scenarios, result.agents, result.pairs), (6, 1, 6))
        # These values are not skewed, so the interval is the plain t interval.
        half_width = plain_t_half_width(values, T_5)
        self.assertAlmostEqual(result.interval.lower, 3.5 - half_width, places=8)
        self.assertAlmostEqual(result.interval.upper, 3.5 + half_width, places=8)
        self.assertEqual((result.interval.no_change, result.interval.confidence), (0.0, 0.95))

    def test_agents_on_one_scenario_do_not_narrow_the_interval(self) -> None:
        table = [[1, 0, 1], [0, 0, 1], [1, 1, 1], [0, 0, 0], [1, 0, 0], [0, 1, 1], [1, 1, 0]]
        after = [[1, 1, 1], [0, 1, 1], [1, 1, 1], [1, 0, 0], [1, 0, 0], [1, 1, 1], [1, 1, 0]]
        one = paired_difference(runs(table), runs(after))
        three = paired_difference(runs(table, ("a", "b", "c")), runs(after, ("a", "b", "c")))
        assert isinstance(one, Comparison) and isinstance(three, Comparison)
        self.assertEqual((three.scenarios, three.agents, three.pairs), (7, 3, 63))
        self.assertAlmostEqual(three.interval.lower, one.interval.lower)
        self.assertAlmostEqual(three.interval.upper, one.interval.upper)
        self.assertEqual(three.p_value, one.p_value)

    def test_repeats_and_agents_are_averaged_in_the_scenario_and_each_agent_counts_the_same(self) -> None:
        before = [Measurement(f"s{s}", agent, r, 0.0) for s in range(6) for agent, n in (("a", 1), ("b", 3)) for r in range(n)]
        after = [
            Measurement(f"s{s}", agent, r, float(s) if agent == "a" else 0.0)
            for s in range(6)
            for agent, n in (("a", 1), ("b", 3))
            for r in range(n)
        ]
        result = paired_difference(before, after)
        assert isinstance(result, Comparison)
        # Agent a changes by the scenario's number and agent b by nothing, so the scenario changes by half of it.
        self.assertAlmostEqual(result.estimate, 2.5 / 2)

    def test_the_order_of_the_runs_changes_nothing(self) -> None:
        rng = random.Random(5)
        before = runs([[rng.random() for _ in range(4)] for _ in range(9)], ("a", "b"))
        after = runs([[rng.random() for _ in range(4)] for _ in range(9)], ("a", "b"))
        expected = paired_difference(before, after)
        rng.shuffle(before)
        rng.shuffle(after)
        self.assertEqual(paired_difference(before, after), expected)

    def test_each_agent_alone_is_a_separate_view(self) -> None:
        before = runs(HARM, ("a", "b"))
        after = runs(NO_HARM, ("a", "b"))
        result = by_agent(paired_difference, before, after)
        self.assertEqual(sorted(result), ["a", "b"])
        for comparison in result.values():
            assert isinstance(comparison, Comparison)
            self.assertEqual((comparison.agents, comparison.scenarios, comparison.pairs), (1, 18, 90))
        refused = by_agent(paired_ratio, before, after)
        self.assertEqual({item.reason for item in refused.values()}, {RefusalReason.NOT_POSITIVE})  # type: ignore[union-attr]


class IntervalTest(unittest.TestCase):
    def test_the_side_of_the_few_far_scenarios_is_longer_and_no_side_is_shorter_than_plain_t(self) -> None:
        values = [-0.6, -0.4, 0.0, 0.0, 0.0, 0.0]
        result = differences(values)
        assert isinstance(result, Comparison)
        half_width = plain_t_half_width(values, T_5)
        below = result.estimate - result.interval.lower
        above = result.interval.upper - result.estimate
        self.assertGreater(below, half_width * 1.05)
        self.assertGreaterEqual(above, half_width * (1 - 1e-9))
        mirrored = differences([-value for value in values])
        assert isinstance(mirrored, Comparison)
        self.assertAlmostEqual(mirrored.interval.upper, -result.interval.lower)
        self.assertAlmostEqual(mirrored.interval.lower, -result.interval.upper)

    def test_the_interval_does_not_exclude_no_change_when_the_sign_flip_cannot(self) -> None:
        # Harm in 4 scenarios of 18: the sign flip can reach 2 / 16 at best, whatever the t interval says.
        result = paired_difference(runs(HARM), runs(NO_HARM))
        assert isinstance(result, Comparison)
        self.assertEqual(result.p_value, 0.125)
        self.assertAlmostEqual(result.estimate, -0.1)
        self.assertLess(result.interval.lower, -0.2)
        self.assertEqual(result.interval.upper, 0.0)
        # With harm in 6 scenarios it reaches 2 / 64, and the interval may exclude no change.
        six = paired_difference(runs([[1, 1, 0, 0, 0]] * 6 + [[0] * 5] * 12), runs(NO_HARM))
        assert isinstance(six, Comparison)
        self.assertEqual(six.p_value, 0.03125)
        self.assertLess(six.interval.upper, 0.0)

    def test_a_constant_change_with_rounding_noise_is_refused(self) -> None:
        before = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
        after = [value + 0.1 for value in before]
        self.assertGreater(len({new - old for old, new in zip(before, after)}), 1)
        result = paired_difference(runs([[value] for value in before]), runs([[value] for value in after]))
        assert isinstance(result, NotEnoughData)
        self.assertEqual((result.reason, result.number_needed, result.available), (RefusalReason.NO_SPREAD, None, 7))
        self.assertIn("All 7 scenarios give the same value, 0.1", result.detail)
        large = paired_difference(runs([[1e9 + value] for value in before]), runs([[1e9 + value + 0.1] for value in before]))
        assert isinstance(large, NotEnoughData)
        self.assertEqual(large.reason, RefusalReason.NO_SPREAD)
        real = paired_difference(runs([[value] for value in before]), runs([[value + 0.1] for value in before[:-1]] + [[0.81]]))
        self.assertIsInstance(real, Comparison)

    def test_sums_are_exact_so_the_last_digit_does_not_depend_on_python(self) -> None:
        # Added from left to right in double precision, the first scenario's sum is 4 or 2, not 3.
        table = [[1e16, 3.0, -1e16], [0.1, 0.2, 0.3], [0.1, 0.2, 0.3], [0.7, 0.1, 0.1], [0.1] * 3, [0.3] * 3]
        result = paired_difference(runs([[0.0] * 3] * 6), runs(table))
        assert isinstance(result, Comparison)
        means = [1.0, math.fsum([0.1, 0.2, 0.3]) / 3, math.fsum([0.1, 0.2, 0.3]) / 3, math.fsum([0.7, 0.1, 0.1]) / 3, 0.1, 0.3]
        means[4] = math.fsum([0.1] * 3) / 3
        means[5] = math.fsum([0.3] * 3) / 3
        self.assertEqual(result.estimate, math.fsum(means) / 6)
        self.assertEqual(result.candidate, math.fsum(means) / 6)

    def test_values_too_large_for_a_finite_interval_are_an_error_not_nan(self) -> None:
        for values in ([1e308, 1e308, 1e308, -1e308, -1e308, -1e308], [1.7e308, 1.6e308, 1.5e308, 1.7e308, 1e308, 1e308]):
            with self.assertRaisesRegex(ValueError, "too large"):
                differences(values)
        with self.assertRaisesRegex(ValueError, "too large"):
            paired_variance_change(runs([[0, 1]] * 6), runs([[0, 1e200 * (1 + s)] for s in range(6)]))

    def test_very_small_and_very_large_values_keep_their_interval(self) -> None:
        values = [1.0, 2.0, 3.0, -1.0, 5.0, 1.5, 0.5]
        expected = differences(values)
        assert isinstance(expected, Comparison)
        for scale in (1e-300, 1e-150, 1e150, 1e300):
            result = differences([value * scale for value in values])
            assert isinstance(result, Comparison)
            self.assertEqual(result.p_value, expected.p_value)
            self.assertAlmostEqual(result.interval.lower / scale, expected.interval.lower)
            self.assertAlmostEqual(result.interval.upper / scale, expected.interval.upper)
        for value in (math.nan, math.inf, -math.inf, 10**400, True, "1", None):
            with self.assertRaises(ValueError, msg=value):
                Measurement("s", "a", 0, value)  # type: ignore[arg-type]

    def test_confidence_changes_the_width(self) -> None:
        values = [0.1, 0.4, 0.2, 0.5, 0.3, 0.9, 0.2]
        wide = paired_difference(runs([[0.0]] * 7), runs([[v] for v in values]), confidence=0.99)
        narrow = paired_difference(runs([[0.0]] * 7), runs([[v] for v in values]), confidence=0.9)
        assert isinstance(wide, Comparison) and isinstance(narrow, Comparison)
        self.assertLess(wide.interval.lower, narrow.interval.lower)
        self.assertGreater(wide.interval.upper, narrow.interval.upper)


class SignFlipTest(unittest.TestCase):
    def test_ties_are_judged_relative_to_the_size_of_the_values(self) -> None:
        values = [3, 0, 3, 2, -1, -1, -1, -1]
        for scale in (1, 100000.1, 1e-9, 1e12 / 7):
            result = differences([value * scale for value in values])
            assert isinstance(result, Comparison)
            self.assertEqual(result.p_value, 0.578125, scale)

    def test_every_pattern_is_counted(self) -> None:
        rng = random.Random(11)
        values = [round(rng.gauss(0.4, 1), 2) for _ in range(13)]
        observed = abs(sum(values))
        extreme = sum(
            abs(sum(sign * value for sign, value in zip(signs, values))) >= observed - 1e-9
            for signs in itertools.product((1, -1), repeat=len(values))
        )
        result = differences(values)
        assert isinstance(result, Comparison)
        self.assertEqual(result.p_value, extreme / 2**13)
        self.assertEqual(result.p_value_method, "sign flip of scenarios, every pattern counted")
        all_one_way = differences([0.1, 0.2, 0.3, 0.4, 0.5, 0.6])
        assert isinstance(all_one_way, Comparison)
        self.assertEqual(all_one_way.p_value, 2 / 64)

    def test_values_that_cancel_have_a_p_value_of_one(self) -> None:
        for values in ([1.0, -1.0, 2.0, -2.0, 3.0, -3.0], [0.1, 0.2, -0.3, 0.7, -0.7, 0.0, 1e-17]):
            result = differences(values)
            assert isinstance(result, Comparison)
            self.assertEqual(result.p_value, 1.0)
            self.assertTrue(result.interval.lower < 0 < result.interval.upper)

    def test_a_p_value_is_a_share(self) -> None:
        rng = random.Random(23)
        for _ in range(300):
            values = [rng.choice((-2, -1, 0, 0, 1, 2, 5)) * rng.choice((1.0, 0.1)) for _ in range(rng.randint(6, 12))]
            result = differences(values)
            if isinstance(result, Comparison):
                moving = sum(1 for value in values if value)
                self.assertTrue(2 / 2**moving <= result.p_value <= 1, values)

    def test_many_scenarios_use_random_patterns_with_a_stored_seed(self) -> None:
        count = EXACT_SIGN_FLIP_SCENARIOS + 10
        values = [math.sin(index) + 0.3 for index in range(count)]
        result = differences(values)
        assert isinstance(result, Comparison)
        self.assertEqual(result.p_value_method, f"sign flip of scenarios, {SIGN_FLIP_DRAWS} random patterns, seed {SIGN_FLIP_SEED}")
        self.assertEqual(result, differences(values))
        self.assertTrue(1 / (SIGN_FLIP_DRAWS + 1) <= result.p_value < 0.05)
        none = differences([math.sin(index) for index in range(count)])
        assert isinstance(none, Comparison)
        self.assertGreater(none.p_value, 0.2)


class EachMeasureByItselfTest(unittest.TestCase):
    def test_a_flat_success_rate_does_not_hide_a_doubled_cost(self) -> None:
        success = runs([[1, 1, 1]] * 18, ("a", "b"))
        cost_before = runs([[10 + scenario, 11 + scenario, 12 + scenario] for scenario in range(18)], ("a", "b"))
        cost_after = runs([[20 + scenario, 23 + scenario, 24 + 3 * scenario] for scenario in range(18)], ("a", "b"))
        flat = paired_difference(success, success)
        cost = paired_ratio(cost_before, cost_after)
        assert isinstance(flat, NotEnoughData) and isinstance(cost, Comparison)
        self.assertEqual((flat.reason, flat.number_needed), (RefusalReason.NO_SPREAD, None))
        self.assertFalse(flat)
        self.assertIn("All 18 scenarios give the same value, 0,", flat.detail)
        self.assertTrue(1.8 < cost.interval.lower < cost.estimate < cost.interval.upper < 2.0)
        self.assertLess(cost.p_value, 0.001)


class RefusalTest(unittest.TestCase):
    def test_a_pair_with_half_missing_is_reported_and_never_dropped(self) -> None:
        before = runs(HARM)
        after = runs(NO_HARM)
        del after[7]
        result = paired_difference(before, after)
        assert isinstance(result, NotEnoughData)
        self.assertEqual((result.reason, result.number_needed, result.available), (RefusalReason.MISSING_PAIRS, 1, 89))
        self.assertEqual(result.missing, (("s01", "a", 2),))
        self.assertIn("0 runs have no baseline and 1 have no candidate", result.detail)
        self.assertIs(paired_ratio(before, after).reason, RefusalReason.MISSING_PAIRS)  # type: ignore[union-attr]

    def test_fewer_scenarios_than_the_minimum_are_refused_whatever_the_repeats(self) -> None:
        table = [[index % 2] * 50 for index in range(5)]
        for compare in (paired_difference, paired_ratio, paired_variance_change, paired_disagreement_change):
            result = compare(runs(table), runs(table))
            assert isinstance(result, NotEnoughData)
            self.assertEqual((result.reason, result.number_needed, result.available), (RefusalReason.TOO_FEW_SCENARIOS, 1, 5))
        for minimum in (5, 2, 0, True, 6.0):
            with self.assertRaises(ValueError):
                paired_difference(runs(HARM), runs(NO_HARM), minimum_scenarios=minimum)  # type: ignore[arg-type]
        raised = paired_difference(runs(HARM), runs(NO_HARM), minimum_scenarios=20)
        assert isinstance(raised, NotEnoughData)
        self.assertEqual((raised.reason, raised.number_needed), (RefusalReason.TOO_FEW_SCENARIOS, 2))

    def test_scenarios_with_different_agents_are_refused(self) -> None:
        before = runs(HARM, ("a", "b"))[:-5]
        after = runs(NO_HARM, ("a", "b"))[:-5]
        result = paired_difference(before, after)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.UNEVEN_AGENTS)

    def test_no_runs_are_refused_and_wrong_input_is_an_error(self) -> None:
        result = paired_difference([], [])
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.NO_RUNS)
        with self.assertRaisesRegex(ValueError, "two runs"):
            paired_difference(runs(HARM) + runs(HARM)[:1], runs(NO_HARM))
        with self.assertRaises(TypeError):
            paired_difference([1.0], [2.0])  # type: ignore[list-item]
        for arguments in (("", "a", 0), ("s", "", 0), ("s", "a", ""), ("s", "a", -1.5), ("s", "a", True)):
            with self.assertRaises(ValueError, msg=arguments):
                Measurement(*arguments, 1.0)  # type: ignore[arg-type]


class RatioTest(unittest.TestCase):
    def test_the_estimate_is_the_geometric_mean_of_the_scenarios_ratios(self) -> None:
        before = runs([[10, 30], [5, 5], [1, 3], [8, 8], [100, 300], [7, 7]])
        after = runs([[40, 40], [5, 15], [4, 4], [4, 4], [100, 100], [14, 14]])
        result = paired_ratio(before, after)
        assert isinstance(result, Comparison)
        self.assertAlmostEqual(result.estimate, (2 * 2 * 2 * 0.5 * 0.5 * 2) ** (1 / 6))
        self.assertEqual(result.interval.no_change, 1.0)
        self.assertTrue(0 < result.interval.lower < result.estimate < result.interval.upper)
        self.assertIn("logarithm", result.interval.method)
        # The sides are means over scenarios, so their quotient is the ratio of the totals: the dear scenario decides it.
        self.assertAlmostEqual(result.candidate / result.baseline, (40 + 10 + 4 + 4 + 100 + 14) / (20 + 5 + 2 + 8 + 200 + 7))

    def test_a_few_dear_scenarios_do_not_decide_the_interval(self) -> None:
        rng = random.Random(3)
        sizes = [1, 2, 3, 5, 8, 13, 400, 9000]
        before = runs([[size * rng.uniform(0.9, 1.1) for _ in range(3)] for size in sizes])
        after = runs([[size * 1.03 * rng.uniform(0.9, 1.1) for _ in range(3)] for size in sizes])
        result = paired_ratio(before, after)
        assert isinstance(result, Comparison)
        self.assertTrue(0.9 < result.interval.lower < 1.03 < result.interval.upper < 1.2)

    def test_a_ratio_to_zero_is_refused_and_a_negative_value_is_an_error(self) -> None:
        before = runs([[1, 2]] * 5 + [[0, 0]])
        after = runs([[1, 3]] * 6)
        result = paired_ratio(before, after)
        assert isinstance(result, NotEnoughData)
        self.assertEqual((result.reason, result.number_needed), (RefusalReason.NOT_POSITIVE, None))
        with self.assertRaisesRegex(ValueError, "not negative"):
            paired_ratio(runs([[1, -2]] * 6), after)
        zero_run = paired_ratio(runs([[0, 2], [1, 2], [0, 5], [1, 1], [2, 2], [3, 3]]), after)
        self.assertIsInstance(zero_run, Comparison)

    def test_the_same_ratio_everywhere_is_refused(self) -> None:
        before = runs([[1 + scenario, 2] for scenario in range(8)])
        after = runs([[2 * (1 + scenario), 4] for scenario in range(8)])
        result = paired_ratio(before, after)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.NO_SPREAD)
        self.assertIn("All 8 scenarios give the same value, 2, for candidate divided by baseline", result.detail)
        self.assertNotIn("0.693", result.detail)
        third = paired_ratio(runs([[3.0]] * 6), runs([[1.0]] * 6))
        assert isinstance(third, NotEnoughData)
        self.assertIn("the same value, 0.333333,", third.detail)


class VarianceTest(unittest.TestCase):
    def test_change_in_variance_over_repeats(self) -> None:
        # The variance of 0, s, 2s is s squared, and the candidate spreads twice as far.
        before = runs([[0, s, 2 * s] for s in range(1, 8)], ("a", "b"))
        after = runs([[0, 2 * s, 4 * s] for s in range(1, 8)], ("a", "b"))
        result = paired_variance_change(before, after)
        assert isinstance(result, Comparison)
        self.assertAlmostEqual(result.baseline, sum(s * s for s in range(1, 8)) / 7)
        self.assertAlmostEqual(result.candidate, 4 * result.baseline)
        self.assertAlmostEqual(result.estimate, 3 * result.baseline)
        self.assertGreater(result.interval.lower, 0)
        self.assertEqual(result.interval.no_change, 0.0)

    def test_scenarios_without_variance_on_one_side_are_used(self) -> None:
        before = runs([[5, 5, 5]] * 3 + [[1, 2, 3], [2, 4, 9], [1, 1, 2]])
        after = runs([[5, 6, 5], [5, 5, 5], [5, 5, 5], [1, 2, 3], [2, 4, 4], [1, 1, 1]])
        self.assertIsInstance(paired_variance_change(before, after), Comparison)

    def test_chance_that_two_repeats_end_differently(self) -> None:
        # Two of four repeats succeed: 4 of the 6 pairs of repeats differ. One of four: 3 of 6.
        before = runs([[1, 1, 0, 0]] * 7)
        after = runs([[1, 1, 1, 1]] * 3 + [[1, 0, 0, 0]] * 4)
        result = paired_disagreement_change(before, after)
        assert isinstance(result, Comparison)
        self.assertAlmostEqual(result.baseline, 4 / 6)
        self.assertAlmostEqual(result.candidate, (3 * 0 + 4 * 3 / 6) / 7)
        self.assertAlmostEqual(result.estimate, result.candidate - result.baseline)
        self.assertLess(result.interval.upper, 0)
        with self.assertRaisesRegex(ValueError, "1.0 or 0.0"):
            paired_disagreement_change(runs([[0.5, 1]] * 7), runs([[0, 1]] * 7))

    def test_one_run_has_no_variance(self) -> None:
        before = runs([[1, 0]] * 5) + [Measurement("s99", "a", 0, 1.0)]
        after = runs([[1, 1]] * 5) + [Measurement("s99", "a", 0, 0.0)]
        result = paired_variance_change(before, after)
        assert isinstance(result, NotEnoughData)
        self.assertEqual((result.reason, result.number_needed, result.available), (RefusalReason.ONE_RUN, 1, 5))

    def test_repeats_that_never_differ_on_either_side_are_refused(self) -> None:
        result = paired_disagreement_change(runs([[1, 1, 1]] * 8), runs([[0, 0, 0]] * 8))
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.NO_SPREAD)
        noise = paired_variance_change(
            runs([[1e9 + 0.1 * s, 1e9 + 0.1 * s + 0.3] for s in range(7)]),
            runs([[2e9 + 0.1 * s, 2e9 + 0.1 * s + 0.3] for s in range(7)]),
        )
        assert isinstance(noise, NotEnoughData)
        self.assertEqual(noise.reason, RefusalReason.NO_SPREAD)


if __name__ == "__main__":
    unittest.main()
