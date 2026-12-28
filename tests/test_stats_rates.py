import math
import unittest

from plotarmor import stats
from plotarmor.stats import (
    EventRate,
    Measurement,
    NotEnoughData,
    Proportion,
    RefusalReason,
    SpreadSummary,
    event_rate,
    proportion,
    summarize_repeats,
)
from tests.stats_support import HARM, NO_HARM, runs


class ProportionTest(unittest.TestCase):
    def test_matches_published_wilson_limits(self) -> None:
        # Newcombe, Statistics in Medicine 17, 1998, table I, method 3.
        for successes, trials, lower, upper in (
            (81, 263, 0.2553, 0.3662),
            (15, 148, 0.0624, 0.1605),
            (0, 20, 0.0000, 0.1611),
            (1, 29, 0.0061, 0.1718),
            (29, 29, 0.8830, 1.0000),
        ):
            result = proportion(successes, trials)
            assert isinstance(result, Proportion)
            self.assertAlmostEqual(result.lower, lower, places=4)
            self.assertAlmostEqual(result.upper, upper, places=4)
            self.assertEqual((result.successes, result.trials, result.rate), (successes, trials, successes / trials))

    def test_limits_stay_within_zero_and_one(self) -> None:
        for trials in (2, 3, 7, 50, 10**6, 10**15):
            for successes in (0, 1, trials - 1, trials):
                result = proportion(successes, trials)
                assert isinstance(result, Proportion)
                self.assertTrue(0 <= result.lower <= result.rate <= result.upper <= 1, (successes, trials))
            self.assertEqual(proportion(0, trials).lower, 0.0)  # type: ignore[union-attr]
            self.assertEqual(proportion(trials, trials).upper, 1.0)  # type: ignore[union-attr]

    def test_one_run_gives_a_count_and_no_rate(self) -> None:
        result = proportion(1, 1)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.ONE_RUN)
        self.assertEqual((result.observed, result.available, result.number_needed), (1, 1, 1))
        self.assertIn("count, not a rate", result.detail)
        for name in ("rate", "lower", "upper", "estimate"):
            self.assertFalse(hasattr(result, name))

    def test_the_minimum_cannot_be_lowered_and_no_other_function_gives_a_rate_for_one_run(self) -> None:
        for minimum in (1, 0, -1, True, 2.0):
            with self.assertRaises(ValueError):
                proportion(1, 1, minimum_trials=minimum)  # type: ignore[arg-type]
        self.assertFalse(hasattr(stats, "wilson_interval"))
        self.assertFalse(hasattr(stats, "wilson"))
        self.assertIsInstance(event_rate([Measurement("s", "a", 0, 1.0)]), NotEnoughData)

    def test_five_runs_with_a_minimum_of_ten_say_too_few_runs(self) -> None:
        result = proportion(1, 5, minimum_trials=10)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.TOO_FEW_RUNS)
        self.assertEqual((result.observed, result.available, result.number_needed), (1, 5, 5))

    def test_no_runs_are_refused(self) -> None:
        result = proportion(0, 0)
        assert isinstance(result, NotEnoughData)
        self.assertEqual((result.reason, result.number_needed), (RefusalReason.NO_RUNS, 2))

    def test_a_refusal_is_false(self) -> None:
        self.assertFalse(proportion(0, 1))
        self.assertTrue(proportion(0, 2))

    def test_invalid_input_is_an_error(self) -> None:
        for arguments in ((3, 2), (-1, 2), (1.0, 2), (True, 2), (1, 10**400), (1, 2.5)):
            with self.assertRaises(ValueError, msg=arguments):
                proportion(*arguments)  # type: ignore[arg-type]
        for confidence in (math.nan, math.inf, 0, 1, 95, "0.95"):
            with self.assertRaises(ValueError, msg=confidence):
                proportion(1, 2, confidence=confidence)  # type: ignore[arg-type]


class EventRateTest(unittest.TestCase):
    def test_zero_of_ninety_has_an_upper_bound_that_depends_on_the_scenarios(self) -> None:
        result = event_rate(runs(NO_HARM))
        assert isinstance(result, EventRate)
        self.assertEqual((result.events, result.trials, result.scenarios, result.scenarios_with_events), (0, 90, 18, 0))
        self.assertEqual((result.rate, result.lower), (0.0, 0.0))
        assert result.bound_if_independent is not None
        # If no trial in n has the event, a rate p has the chance (1 - p) ** n of showing that. It is 5% at these rates.
        self.assertAlmostEqual((1 - result.bound_if_independent) ** 90, 0.05, places=12)
        self.assertAlmostEqual((1 - result.upper) ** 18, 0.05, places=12)
        self.assertEqual(
            result.sentence,
            "0 of 90 trials in 18 scenarios. This does not show that it never happens. With 95% confidence the true "
            "rate is below 3.3% if all trials are independent, and below 15.3% if trials of one scenario always end "
            "alike. The truth is between the two. More repeats move only the first number; more scenarios move both.",
        )

    def test_more_repeats_lower_only_the_bound_for_independent_trials(self) -> None:
        few = event_rate(runs([[0] * 5] * 18))
        many = event_rate(runs([[0] * 50] * 18))
        more_scenarios = event_rate(runs([[0] * 5] * 36))
        assert isinstance(few, EventRate) and isinstance(many, EventRate) and isinstance(more_scenarios, EventRate)
        assert few.bound_if_independent is not None and many.bound_if_independent is not None
        self.assertEqual(many.upper, few.upper)
        self.assertLess(many.bound_if_independent, few.bound_if_independent / 9)
        self.assertLess(more_scenarios.upper, few.upper * 0.6)

    def test_a_count_of_zero_or_of_all_below_the_minimum_of_scenarios_is_only_a_count(self) -> None:
        for table, minimum, observed, needed in (
            ([[0] * 5] * 18, 20, 0, 2),
            ([[1] * 5] * 18, 20, 90, 2),
            ([[0] * 30], 6, 0, 5),
            ([[1] * 30] * 5, 6, 150, 1),
        ):
            result = event_rate(runs(table), minimum_scenarios=minimum)
            assert isinstance(result, NotEnoughData)
            self.assertEqual(
                (result.reason, result.number_needed, result.observed),
                (RefusalReason.TOO_FEW_SCENARIOS, needed, observed),
            )
        self.assertIn("0 of 90 trials. Show the count.", event_rate(runs(NO_HARM), minimum_scenarios=20).detail)  # type: ignore[union-attr]
        self.assertIsInstance(event_rate(runs(NO_HARM), minimum_scenarios=18), EventRate)

    def test_a_count_of_zero_with_different_agents_in_the_scenarios_is_refused(self) -> None:
        result = event_rate(runs(NO_HARM, ("a", "b"))[:-5])
        assert isinstance(result, NotEnoughData)
        self.assertEqual((result.reason, result.observed), (RefusalReason.UNEVEN_AGENTS, 0))

    def test_every_trial_is_the_mirror_of_none(self) -> None:
        result = event_rate(runs([[1] * 5] * 18))
        none = event_rate(runs(NO_HARM))
        assert isinstance(result, EventRate) and isinstance(none, EventRate)
        assert result.bound_if_independent is not None and none.bound_if_independent is not None
        self.assertEqual((result.rate, result.upper, result.scenarios_with_events), (1.0, 1.0, 18))
        self.assertAlmostEqual(result.lower, 1 - none.upper)
        self.assertAlmostEqual(result.bound_if_independent, 1 - none.bound_if_independent)
        self.assertIn("does not show that it always happens", result.sentence)
        self.assertIn("above 96.7% if all trials are independent, and above 84.7%", result.sentence)

    def test_harm_in_few_scenarios_gets_a_wider_interval_than_independent_trials_would(self) -> None:
        result = event_rate(runs(HARM))
        independent = proportion(9, 90)
        assert isinstance(result, EventRate) and isinstance(independent, Proportion)
        self.assertEqual((result.events, result.trials, result.scenarios_with_events), (9, 90, 4))
        self.assertAlmostEqual(result.rate, 0.1)
        self.assertIsNone(result.bound_if_independent)
        self.assertTrue(0 <= result.lower < independent.lower < 0.1 < independent.upper < result.upper <= 1)
        self.assertIn("9 of 90 trials, in 4 of 18 scenarios. The rate over the scenarios is 10.0%", result.sentence)

    def test_agents_on_one_scenario_are_not_more_evidence(self) -> None:
        one = event_rate(runs(HARM))
        three = event_rate(runs(HARM, agents=("a", "b", "c")))
        assert isinstance(one, EventRate) and isinstance(three, EventRate)
        self.assertEqual((three.events, three.trials), (27, 270))
        self.assertAlmostEqual(three.lower, one.lower)
        self.assertAlmostEqual(three.upper, one.upper)

    def test_scenarios_with_the_same_rate_count_their_trials(self) -> None:
        result = event_rate(runs([[1, 0, 0]] * 6))
        independent = proportion(6, 18)
        assert isinstance(result, EventRate) and isinstance(independent, Proportion)
        self.assertAlmostEqual(result.lower, independent.lower)
        self.assertAlmostEqual(result.upper, independent.upper)
        self.assertIn("Wilson", result.method)
        self.assertEqual(
            result.sentence,
            "6 of 18 trials, in 6 of 6 scenarios. The rate over the scenarios is 33.3%, and its 95% interval is 16.3% "
            "to 56.3%. Every scenario gave the same rate, so the interval is made from the trials, as if they were "
            "independent.",
        )
        self.assertNotIn("made from the scenarios", result.sentence)
        self.assertIn("made from the scenarios, not from the trials", event_rate(runs(HARM)).sentence)  # type: ignore[union-attr]

    def test_few_scenarios_with_some_events_give_a_count(self) -> None:
        result = event_rate(runs(HARM[:5]))
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.TOO_FEW_SCENARIOS)
        self.assertEqual((result.observed, result.available, result.number_needed), (9, 5, 1))
        self.assertIn("9 of 25 trials", result.detail)
        raised = event_rate(runs(HARM), minimum_scenarios=20)
        assert isinstance(raised, NotEnoughData)
        self.assertEqual((raised.reason, raised.number_needed), (RefusalReason.TOO_FEW_SCENARIOS, 2))

    def test_one_run_and_no_runs_are_refused(self) -> None:
        one = event_rate([Measurement("s", "a", 0, 0.0)])
        none = event_rate([])
        assert isinstance(one, NotEnoughData) and isinstance(none, NotEnoughData)
        self.assertEqual((one.reason, one.observed, one.number_needed), (RefusalReason.ONE_RUN, 0, 1))
        self.assertEqual(none.reason, RefusalReason.NO_RUNS)
        self.assertFalse(one)

    def test_invalid_runs_are_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "1.0 if the event happened"):
            event_rate(runs([[0, 0.5]] * 6))
        with self.assertRaisesRegex(ValueError, "two runs"):
            event_rate([Measurement("s", "a", 0, 0.0), Measurement("s", "a", 0, 1.0)])
        with self.assertRaises(TypeError):
            event_rate([0.0, 1.0])  # type: ignore[list-item]
        with self.assertRaises(ValueError):
            event_rate(runs(HARM), minimum_scenarios=3)


class RepeatsTest(unittest.TestCase):
    def test_summary_has_the_count_the_median_and_the_quantiles(self) -> None:
        result = summarize_repeats([4, 1, 3, 2])
        self.assertEqual(result, SpreadSummary(4, 2.5, 1.75, 3.25, 0.6))

    def test_one_repeat_is_not_perfectly_stable(self) -> None:
        result = summarize_repeats([12.0])
        assert isinstance(result, NotEnoughData)
        self.assertFalse(result)
        self.assertEqual((result.reason, result.available, result.number_needed), (RefusalReason.ONE_RUN, 1, 1))
        self.assertFalse(hasattr(result, "relative_spread"))
        empty = summarize_repeats([])
        assert isinstance(empty, NotEnoughData)
        self.assertEqual((empty.reason, empty.number_needed), (RefusalReason.NO_RUNS, 2))

    def test_two_equal_repeats_have_no_spread_and_a_median_of_zero_has_no_relative_spread(self) -> None:
        same = summarize_repeats([3.0, 3.0])
        around_zero = summarize_repeats([-1.0, 1.0])
        assert isinstance(same, SpreadSummary) and isinstance(around_zero, SpreadSummary)
        self.assertEqual(same.relative_spread, 0.0)
        self.assertIsNone(around_zero.relative_spread)

    def test_values_that_are_not_finite_numbers_are_an_error(self) -> None:
        for values in ([math.nan, 1.0], [math.inf, 1.0], [True, 1.0], ["1", 1.0]):
            with self.assertRaises(ValueError):
                summarize_repeats(values)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "too large"):
            summarize_repeats([-1e308, 1e308])


if __name__ == "__main__":
    unittest.main()
