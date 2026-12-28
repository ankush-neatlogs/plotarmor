import math
import random
import unittest

from plotarmor.stats import (
    ConfidenceInterval,
    GateDirection,
    GateResult,
    Measurement,
    MetricEstimate,
    NotEnoughData,
    PairedComparison,
    RateEstimate,
    RatioComparison,
    RefusalReason,
    VarianceChange,
    assess_failure_rate,
    assess_proportion,
    evaluate_gate,
    holm_adjust,
    holm_adjust_named,
    paired_comparison,
    paired_comparison_by_agent,
    paired_ratio,
    repeats_for_mean_precision,
    repeats_for_proportion_precision,
    repeats_to_rule_out_failure_rate,
    summarize_repeats,
    variance_change,
    wilson_interval,
    zero_failure_upper_bound,
)
from plotarmor.stats.core import _mean


class WilsonTest(unittest.TestCase):
    def test_matches_hand_calculation_for_five_of_twenty(self) -> None:
        # Brown, Cai, and DasGupta, Statistical Science 16(2), 2001, equation 5.
        result = wilson_interval(5, 20)
        self.assertAlmostEqual(result.lower, 0.1118617, places=6)
        self.assertAlmostEqual(result.upper, 0.4687009, places=6)
        self.assertEqual((result.successes, result.trials), (5, 20))

    def test_zero_and_all_successes_are_clamped(self) -> None:
        for successes in (0, 30):
            result = wilson_interval(successes, 30)
            self.assertGreaterEqual(result.lower, 0)
            self.assertLessEqual(result.upper, 1)
            self.assertEqual(result.rate, successes / 30)

    def test_zero_failures_uses_one_sided_exact_bound(self) -> None:
        result = zero_failure_upper_bound(30)
        expected = 1 - 0.05 ** (1 / 30)
        self.assertAlmostEqual(result.upper_bound, expected, places=12)
        self.assertAlmostEqual(result.upper_bound, 0.09503, places=4)
        self.assertIn("0 observed failures in 30 runs", result.statement)

    def test_single_run_is_not_a_published_rate(self) -> None:
        result = assess_failure_rate(0, 1)
        self.assertIsInstance(result, NotEnoughData)
        self.assertFalse(result)
        self.assertEqual(result.reason, RefusalReason.ONE_RUN)
        self.assertEqual((result.observed, result.available, result.number_needed), (0, 1, 1))
        self.assertFalse(hasattr(result, "rate"))

    def test_minimum_cannot_be_lowered(self) -> None:
        with self.assertRaises(ValueError):
            assess_proportion(1, 1, minimum_trials=1)
        self.assertEqual(wilson_interval(1, 1).rate, 1.0)

    def test_five_runs_with_minimum_ten_has_a_precise_refusal(self) -> None:
        result = assess_proportion(1, 5, minimum_trials=10)
        self.assertEqual(result.reason, RefusalReason.TOO_FEW_RUNS)
        self.assertEqual(result.number_needed, 5)

    def test_invalid_probability_inputs_are_rejected(self) -> None:
        for call in (
            lambda: wilson_interval(1, 2, confidence=math.nan),
            lambda: wilson_interval(1, 2, confidence=math.inf),
            lambda: zero_failure_upper_bound(0),
            lambda: zero_failure_upper_bound(10**310),
            lambda: assess_proportion(3, 2),
            lambda: repeats_to_rule_out_failure_rate(1),
        ):
            with self.assertRaises(ValueError):
                call()


class SpreadTest(unittest.TestCase):
    def test_summary_has_n_median_quantiles_and_relative_spread(self) -> None:
        result = summarize_repeats([1, 2, 3, 4])
        self.assertEqual(result.n, 4)
        self.assertEqual(result.median, 2.5)
        self.assertEqual(result.lower_quantile, 1.75)
        self.assertEqual(result.upper_quantile, 3.25)
        self.assertEqual(result.relative_spread, 0.6)

    def test_one_repeat_is_refused(self) -> None:
        result = summarize_repeats([12.0])
        self.assertIsInstance(result, NotEnoughData)
        self.assertFalse(result)
        self.assertEqual((result.reason, result.number_needed), (RefusalReason.ONE_RUN, 1))
        self.assertFalse(hasattr(result, "relative_spread"))

    def test_nan_infinity_and_empty_values_are_rejected_or_refused(self) -> None:
        self.assertEqual(summarize_repeats([]).reason, RefusalReason.EMPTY)
        for values in ([math.nan], [math.inf]):
            with self.assertRaises(ValueError):
                summarize_repeats(values)


class PairedComparisonTest(unittest.TestCase):
    def measurements(self, agents: int = 1) -> tuple[list[Measurement], list[Measurement]]:
        baseline: list[Measurement] = []
        candidate: list[Measurement] = []
        effects = ((0.5, 1.0), (-0.5, -2.0), (0.25, 0.5))
        for scenario, (rate_difference, mean_difference) in zip(("s1", "s2", "s3"), effects):
            for agent in range(agents):
                for repeat in range(2):
                    baseline.append(Measurement(scenario, str(agent), repeat, repeat, 0.5, 10.0))
                    candidate.append(
                        Measurement(
                            scenario,
                            str(agent),
                            repeat,
                            repeat,
                            0.5 + rate_difference,
                            10.0 + mean_difference,
                        )
                    )
        return baseline, candidate

    def test_scenarios_are_the_primary_clusters(self) -> None:
        baseline, candidate = self.measurements(agents=2)
        result = paired_comparison(baseline, candidate, seed=19)
        self.assertIsInstance(result, PairedComparison)
        assert isinstance(result, PairedComparison)
        self.assertEqual((result.clusters, result.pairs), (3, 12))
        self.assertEqual(result.cluster_definition, "all agents and repeats averaged within one scenario")
        self.assertIsInstance(result.rate, MetricEstimate)
        self.assertIsInstance(result.mean, MetricEstimate)
        self.assertIn("scenario differences", result.p_value_method)

    def test_per_agent_view_is_separate(self) -> None:
        baseline, candidate = self.measurements(agents=2)
        result = paired_comparison_by_agent(baseline, candidate)
        self.assertEqual(set(result), {"0", "1"})
        self.assertTrue(all(isinstance(value, PairedComparison) for value in result.values()))
        self.assertTrue(all(value.cluster_definition.startswith("all agents") for value in result.values()))

    def test_each_flat_metric_refuses_without_hiding_the_other(self) -> None:
        baseline, candidate = self.measurements()
        for index, item in enumerate(candidate):
            base = baseline[index]
            candidate[index] = Measurement(item.scenario, item.agent, item.seed, item.repeat, base.rate, item.value + 1)
        result = paired_comparison(baseline, candidate)
        self.assertIsInstance(result.rate, NotEnoughData)
        self.assertFalse(result.rate)
        self.assertIsInstance(result.mean, MetricEstimate)

    def test_missing_pair_and_too_few_scenarios_are_reported(self) -> None:
        baseline, candidate = self.measurements()
        candidate.pop(1)
        missing = paired_comparison(baseline, candidate)
        self.assertEqual(missing.reason, RefusalReason.MISSING_PAIRS)
        self.assertEqual(missing.number_needed, 1)
        self.assertEqual(len(missing.missing), 1)

        one_baseline = [Measurement("s1", "a1", 1, 0, 0, 1)]
        one_candidate = [Measurement("s1", "a1", 1, 0, 1, 2)]
        too_few = paired_comparison(one_baseline, one_candidate)
        self.assertEqual(too_few.reason, RefusalReason.TOO_FEW_CLUSTERS)
        self.assertEqual(too_few.number_needed, 2)

    def test_no_variance_has_no_invented_number_needed(self) -> None:
        baseline, candidate = self.measurements()
        for index, item in enumerate(candidate):
            base = baseline[index]
            candidate[index] = Measurement(item.scenario, item.agent, item.seed, item.repeat, base.rate, base.value + 1)
        result = paired_comparison(baseline, candidate)
        self.assertIsNone(result.mean.number_needed)
        self.assertFalse(result.mean)

    def test_relative_tie_tolerance_and_fsum_are_stable(self) -> None:
        differences = [3, 0, 3, 2, -1, -1, -1, -1]
        baseline = [Measurement(str(i), "a", i, 0, 0.5, 0.0) for i in range(len(differences))]
        candidate = [
            Measurement(str(i), "a", i, 0, 0.5, value * 100000.1)
            for i, value in enumerate(differences)
        ]
        result = paired_comparison(baseline, candidate)
        self.assertIsInstance(result.mean, MetricEstimate)
        assert isinstance(result.mean, MetricEstimate)
        self.assertEqual(result.mean.p_value, 0.578125)
        values = [
            10000000000000,
            1,
            10000000000000000,
            1000,
            -100000,
            1e-12,
            0.001,
            10000000000000,
            -10000000,
            1e-10,
            10,
            10000,
            -1000000,
            -1e-11,
            -1e-09,
            0.01,
            1000000000000,
            -100000000,
            1000000,
            -1000,
        ]
        self.assertEqual(_mean(values), math.fsum(values) / len(values))

    def test_fixed_seed_t_interval_coverage_is_at_least_ninety_three_percent(self) -> None:
        rng = random.Random(20250314)
        covered = 0
        simulations = 500
        for simulation in range(simulations):
            baseline = []
            candidate = []
            for scenario in range(6):
                value = rng.gauss(0, 1)
                baseline.append(Measurement(str(scenario), "a", simulation, 0, 0.5, 0.0))
                candidate.append(Measurement(str(scenario), "a", simulation, 0, 0.5 + value * 0.01, value))
            result = paired_comparison(baseline, candidate, seed=simulation)
            self.assertIsInstance(result.mean, MetricEstimate)
            assert isinstance(result.mean, MetricEstimate)
            covered += result.mean.interval.lower <= 0 <= result.mean.interval.upper
        self.assertGreaterEqual(covered / simulations, 0.93)

    def test_correlated_agents_do_not_create_many_false_alarms(self) -> None:
        rng = random.Random(20250315)
        false_alarms = 0
        simulations = 80
        for simulation in range(simulations):
            baseline = []
            candidate = []
            for scenario in range(18):
                common = rng.gauss(0, 1)
                for agent in range(3):
                    difference = common + rng.gauss(0, 0.2)
                    baseline.append(Measurement(str(scenario), str(agent), simulation, 0, 0.5, 0.0))
                    candidate.append(
                        Measurement(
                            str(scenario),
                            str(agent),
                            simulation,
                            0,
                            0.5 + max(-0.4, min(0.4, difference * 0.02)),
                            difference,
                        )
                    )
            result = paired_comparison(baseline, candidate, seed=simulation)
            self.assertIsInstance(result.mean, MetricEstimate)
            assert isinstance(result.mean, MetricEstimate)
            false_alarms += result.mean.p_value < 0.05
        self.assertLess(false_alarms / simulations, 0.15)

    def test_measurement_rejects_non_finite_values(self) -> None:
        with self.assertRaises(ValueError):
            Measurement("s", "a", 1, 0, math.nan, 1)
        with self.assertRaises(ValueError):
            Measurement("s", "a", 1, 0, 0, math.inf)


class RatioVarianceGateTest(unittest.TestCase):
    def _costs(self, values: list[float]) -> tuple[list[Measurement], list[Measurement]]:
        baseline = [Measurement(str(index), "a", index, 0, 0.5, 100.0) for index in range(len(values))]
        candidate = [Measurement(str(index), "a", index, 0, 0.5, value) for index, value in enumerate(values)]
        return baseline, candidate

    def test_ratio_has_a_change_interval_for_positive_values(self) -> None:
        baseline, candidate = self._costs([101, 98, 105, 99])
        result = paired_ratio(baseline, candidate)
        self.assertIsInstance(result, RatioComparison)
        assert isinstance(result, RatioComparison)
        self.assertGreater(result.ratio, 0)
        self.assertEqual(result.change_interval.estimate, result.ratio - 1)
        self.assertIn("log", result.method)

    def test_ratio_refuses_non_positive_values(self) -> None:
        baseline, candidate = self._costs([101, 98, 0, 99])
        result = paired_ratio(baseline, candidate)
        self.assertEqual(result.reason, RefusalReason.INVALID)
        self.assertIsNone(result.number_needed)

    def test_variance_change_has_a_change_interval(self) -> None:
        baseline = []
        candidate = []
        for scenario in range(4):
            for repeat in range(3):
                baseline.append(Measurement(str(scenario), "a", repeat, repeat, 0.5, repeat + 1))
                candidate.append(Measurement(str(scenario), "a", repeat, repeat, 0.5, 2 * (repeat + 1)))
        result = variance_change(baseline, candidate)
        self.assertIsInstance(result, VarianceChange)
        assert isinstance(result, VarianceChange)
        self.assertAlmostEqual(result.ratio, 4.0)
        self.assertEqual(result.change_interval.estimate, 3.0)

    def test_gate_returns_the_three_local_states(self) -> None:
        interval = ConfidenceInterval(0.04, 0.02, 0.05, 0.95, 18, "test")
        self.assertEqual(evaluate_gate(interval, 0.05, GateDirection.AT_MOST).verdict, "met")
        self.assertEqual(evaluate_gate(interval, 0.01, GateDirection.AT_MOST).verdict, "not met")
        self.assertEqual(evaluate_gate(interval, 0.03, GateDirection.AT_MOST).verdict, "cannot tell")
        self.assertIsInstance(evaluate_gate(interval, 0.01, "at_most"), GateResult)

    def test_log_ratio_coverage_for_skewed_costs_is_close_to_ninety_five_percent(self) -> None:
        rng = random.Random(20250316)
        covered = 0
        simulations = 300
        for simulation in range(simulations):
            baseline = []
            candidate = []
            for scenario in range(18):
                base = rng.lognormvariate(4.5, 1.1)
                candidate_value = base * math.exp(rng.gauss(0, 0.35))
                baseline.append(Measurement(str(scenario), "a", simulation, 0, 0.5, base))
                candidate.append(Measurement(str(scenario), "a", simulation, 0, 0.5, candidate_value))
            result = paired_ratio(baseline, candidate)
            self.assertIsInstance(result, RatioComparison)
            assert isinstance(result, RatioComparison)
            covered += result.interval.lower <= 1 <= result.interval.upper
        self.assertGreaterEqual(covered / simulations, 0.90)
        self.assertLessEqual(covered / simulations, 0.99)


class HolmAndSampleSizeTest(unittest.TestCase):
    def test_holm_matches_step_down_reference(self) -> None:
        # Holm, Scandinavian Journal of Statistics 6(2), 1979, step-down procedure.
        self.assertEqual(holm_adjust((0.01, 0.04, 0.03)), (0.03, 0.06, 0.06))
        self.assertEqual(holm_adjust(()), ())

    def test_holm_keeps_metric_names(self) -> None:
        self.assertEqual(
            holm_adjust_named({"rate": 0.01, "mean": 0.04}),
            {"rate": 0.02, "mean": 0.04},
        )

    def test_sample_helpers_search_real_interval_widths(self) -> None:
        proportion_n = repeats_for_proportion_precision(0.05, expected_rate=0.02)
        observed_successes = math.floor(0.02 * proportion_n + 0.5)
        interval = wilson_interval(observed_successes, proportion_n)
        self.assertGreater(proportion_n, 31)
        self.assertLessEqual((interval.upper - interval.lower) / 2, 0.05)

        mean_n = repeats_for_mean_precision(1, 1)
        self.assertGreater(mean_n, 4)
        self.assertEqual(repeats_for_mean_precision(0, 0.1), 2)

    def test_sample_helper_rejects_invalid_values(self) -> None:
        for call in (
            lambda: repeats_to_rule_out_failure_rate(0),
            lambda: repeats_to_rule_out_failure_rate(1),
            lambda: repeats_for_proportion_precision(math.nan),
            lambda: repeats_for_mean_precision(-1, 0.1),
        ):
            with self.assertRaises(ValueError):
                call()


if __name__ == "__main__":
    unittest.main()
