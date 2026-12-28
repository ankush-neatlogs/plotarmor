import unittest

from plotarmor.stats import (
    Proportion,
    independent_runs_for_rate_precision,
    independent_runs_to_rule_out_rate,
    independent_values_for_mean_precision,
    proportion,
)


def real_half_width(expected_rate: float, runs: int) -> float:
    """Return the half-width of the interval that `runs` runs give at the expected rate, to the nearest run."""

    result = proportion(int(expected_rate * runs + 0.5), runs)
    assert isinstance(result, Proportion)
    return (result.upper - result.lower) / 2


class RunsForARateTest(unittest.TestCase):
    def test_the_real_interval_is_as_narrow_as_promised_for_this_and_every_larger_number(self) -> None:
        for expected_rate, half_width in ((0.02, 0.05), (0.0, 0.05), (1.0, 0.05), (0.5, 0.1), (0.3, 0.03), (0.9, 0.2)):
            runs = independent_runs_for_rate_precision(half_width, expected_rate=expected_rate)
            for larger in range(runs, runs + 300):
                self.assertLessEqual(real_half_width(expected_rate, larger), half_width, (expected_rate, larger))

    def test_the_cases_that_were_wrong(self) -> None:
        # A rate of 0 or 1 gave 1 run, and 0.02 to within 0.05 gave 31 runs, whose real half-width is 0.078.
        self.assertGreater(real_half_width(0.02, 31), 0.07)
        self.assertEqual(independent_runs_for_rate_precision(0.05, expected_rate=0.02), 60)
        self.assertGreaterEqual(independent_runs_for_rate_precision(0.05, expected_rate=0.0), 35)
        self.assertGreaterEqual(independent_runs_for_rate_precision(0.05, expected_rate=1.0), 35)

    def test_it_does_not_ask_for_many_more_runs_than_are_needed(self) -> None:
        runs = independent_runs_for_rate_precision(0.1)
        self.assertEqual(runs, 93)
        self.assertGreater(real_half_width(0.5, runs - 1), 0.1)
        self.assertGreater(real_half_width(0.02, 44), 0.05)

    def test_wrong_arguments_are_an_error_and_an_impossible_request_fails_at_once(self) -> None:
        for half_width in (0, -0.1, 1, float("nan")):
            with self.assertRaises(ValueError):
                independent_runs_for_rate_precision(half_width)
        for expected_rate in (-0.1, 1.1):
            with self.assertRaises(ValueError):
                independent_runs_for_rate_precision(0.05, expected_rate=expected_rate)
        with self.assertRaisesRegex(ValueError, "ask for less"):
            independent_runs_for_rate_precision(1e-7)


class ValuesForAMeanTest(unittest.TestCase):
    def test_a_standard_deviation_of_one_to_within_one_needs_seven_values(self) -> None:
        # Student's t at 97.5%: 2.447 with 6 degrees of freedom, 2.571 with 5, 3.182 with 3.
        # Seven values give 2.447 / sqrt(7) = 0.92, six give 1.05, and four, the old answer, give 1.59.
        self.assertEqual(independent_values_for_mean_precision(1, 1), 7)
        self.assertEqual(independent_values_for_mean_precision(20, 20), 7)

    def test_scenarios_for_a_benchmark(self) -> None:
        # docs/benchmark.md: with a spread of 20 points between scenarios, 60 scenarios give about 5 points.
        self.assertEqual(independent_values_for_mean_precision(0.20, 0.05), 64)
        self.assertEqual(independent_values_for_mean_precision(0, 0.1), 2)
        self.assertEqual(independent_values_for_mean_precision(1, 0.5, confidence=0.9), 13)

    def test_wrong_arguments_are_an_error(self) -> None:
        for arguments in ((-1, 0.1), (1, 0), (1, -1), (float("inf"), 1)):
            with self.assertRaises(ValueError):
                independent_values_for_mean_precision(*arguments)


class RunsToRuleOutTest(unittest.TestCase):
    def test_runs_without_an_event_that_rule_out_a_rate(self) -> None:
        # 0.95 ** 59 is 0.0485 and 0.95 ** 58 is 0.0510.
        self.assertEqual(independent_runs_to_rule_out_rate(0.05), 59)
        self.assertEqual(independent_runs_to_rule_out_rate(0.01), 299)
        self.assertEqual(independent_runs_to_rule_out_rate(0.5, confidence=0.75), 2)
        self.assertEqual(independent_runs_to_rule_out_rate(0.99), 2)

    def test_a_limit_of_one_or_zero_is_an_error_that_says_why(self) -> None:
        with self.assertRaisesRegex(ValueError, "nothing to rule out"):
            independent_runs_to_rule_out_rate(1)
        for limit in (0, -0.1, 1.5, float("nan")):
            with self.assertRaises(ValueError):
                independent_runs_to_rule_out_rate(limit)


if __name__ == "__main__":
    unittest.main()
