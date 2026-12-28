import math
import random
import unittest

from plotarmor.stats import (
    BootstrapInterval,
    ClusterValue,
    Measurement,
    NotEnoughData,
    PairedComparison,
    RateEstimate,
    RefusalReason,
    assess_failure_rate,
    assess_proportion,
    cluster_bootstrap,
    holm_adjust,
    holm_adjust_named,
    paired_comparison,
    repeats_for_mean_precision,
    repeats_for_proportion_precision,
    repeats_to_rule_out_failure_rate,
    summarize_repeats,
    wilson_interval,
    zero_failure_upper_bound,
)


class WilsonTest(unittest.TestCase):
    def test_matches_hand_calculation_for_five_of_twenty(self) -> None:
        # Brown, Cai, and DasGupta, Statistical Science 16(2), 2001, equation 5.
        # The values below come from substituting p=0.25, n=20, z=1.959964.
        result = wilson_interval(5, 20)
        self.assertAlmostEqual(result.lower, 0.1118617, places=6)
        self.assertAlmostEqual(result.upper, 0.4687009, places=6)
        self.assertEqual((result.successes, result.trials), (5, 20))

    def test_zero_and_all_successes_stay_inside_zero_one(self) -> None:
        for successes in (0, 30):
            result = wilson_interval(successes, 30)
            self.assertGreaterEqual(result.lower, 0)
            self.assertLessEqual(result.upper, 1)
            if successes == 0:
                self.assertEqual(result.rate, 0)
            else:
                self.assertEqual(result.rate, 1)

    def test_zero_failures_uses_one_sided_exact_bound(self) -> None:
        result = zero_failure_upper_bound(30)
        expected = 1 - 0.05 ** (1 / 30)
        self.assertAlmostEqual(result.upper_bound, expected, places=12)
        self.assertAlmostEqual(result.upper_bound, 0.09503, places=4)
        self.assertIn("0 observed failures in 30 runs", result.statement)

    def test_single_run_is_not_a_published_rate(self) -> None:
        result = assess_failure_rate(0, 1)
        self.assertIsInstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.ONE_RUN)
        self.assertEqual((result.observed, result.available, result.number_needed), (0, 1, 1))
        self.assertFalse(hasattr(result, "rate"))

    def test_refusal_exposes_no_estimate_number(self) -> None:
        result = assess_proportion(0, 1)
        self.assertIsInstance(result, NotEnoughData)
        assert isinstance(result, NotEnoughData)
        for name in ("rate", "interval", "mean", "estimate", "lower", "upper"):
            self.assertFalse(hasattr(result, name))

    def test_two_runs_publish_count_rate_interval_and_n(self) -> None:
        result = assess_proportion(1, 2)
        self.assertIsInstance(result, RateEstimate)
        assert isinstance(result, RateEstimate)
        self.assertEqual((result.successes, result.trials), (1, 2))
        self.assertEqual(result.rate, 0.5)
        self.assertEqual(result.interval.trials, 2)

    def test_invalid_probability_inputs_are_rejected(self) -> None:
        for call in (
            lambda: wilson_interval(1, 2, confidence=math.nan),
            lambda: wilson_interval(1, 2, confidence=math.inf),
            lambda: zero_failure_upper_bound(0),
            lambda: assess_proportion(3, 2),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_fixed_seed_coverage_is_close_to_nominal(self) -> None:
        rng = random.Random(20250308)
        covered = 0
        trials = 1_000
        true_rate = 0.1
        for _ in range(trials):
            successes = sum(rng.random() < true_rate for _ in range(30))
            interval = wilson_interval(successes, 30)
            covered += interval.lower <= true_rate <= interval.upper
        coverage = covered / trials
        self.assertGreater(coverage, 0.92)
        self.assertLess(coverage, 0.99)


class SpreadTest(unittest.TestCase):
    def test_summary_has_n_median_quantiles_and_relative_spread(self) -> None:
        result = summarize_repeats([1, 2, 3, 4])
        self.assertEqual(result.n, 4)
        self.assertEqual(result.median, 2.5)
        self.assertEqual(result.lower_quantile, 1.75)
        self.assertEqual(result.upper_quantile, 3.25)
        self.assertEqual(result.relative_spread, 0.6)

    def test_identical_zero_values_have_zero_relative_spread(self) -> None:
        result = summarize_repeats([0, 0, 0])
        self.assertEqual(result.relative_spread, 0)

    def test_nan_infinity_and_empty_values_are_rejected(self) -> None:
        for values in ([], [math.nan], [math.inf]):
            with self.assertRaises(ValueError):
                summarize_repeats(values)


class BootstrapTest(unittest.TestCase):
    def test_resamples_whole_scenario_agent_clusters(self) -> None:
        values = [
            ClusterValue("s1", "a1", 0),
            ClusterValue("s1", "a1", 10),
            ClusterValue("s2", "a1", 100),
            ClusterValue("s2", "a1", 110),
        ]
        result = cluster_bootstrap(values, replicates=500, seed=7)
        self.assertIsInstance(result, BootstrapInterval)
        assert isinstance(result, BootstrapInterval)
        self.assertEqual(result.estimate, 55)
        self.assertEqual((result.lower, result.upper), (5, 105))
        self.assertEqual(result.seed, 7)
        self.assertEqual(result, cluster_bootstrap(values, replicates=500, seed=7))
        self.assertNotEqual(result, cluster_bootstrap(values, replicates=500, seed=8))

    def test_invalid_seed_is_rejected_at_the_boundary(self) -> None:
        with self.assertRaises(ValueError):
            cluster_bootstrap([ClusterValue("s1", "a1", 1), ClusterValue("s2", "a1", 2)], seed=1.5)

    def test_one_cluster_is_refused(self) -> None:
        result = cluster_bootstrap([ClusterValue("s1", "a1", 1)], replicates=100)
        self.assertIsInstance(result, NotEnoughData)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.TOO_FEW_CLUSTERS)
        self.assertEqual(result.number_needed, 1)


class PairedComparisonTest(unittest.TestCase):
    def measurements(self) -> tuple[list[Measurement], list[Measurement]]:
        baseline: list[Measurement] = []
        candidate: list[Measurement] = []
        effects = ((0.5, 1.0), (-0.5, -2.0), (0.25, 0.5))
        for scenario, (rate_difference, mean_difference) in zip(("s1", "s2", "s3"), effects):
            for repeat in range(2):
                baseline.append(Measurement(scenario, "a1", 100 + repeat, repeat, 0.5, 10.0))
                candidate.append(
                    Measurement(
                        scenario,
                        "a1",
                        100 + repeat,
                        repeat,
                        0.5 + rate_difference,
                        10.0 + mean_difference,
                    )
                )
        return baseline, candidate

    def test_paired_comparison_uses_cluster_effects_and_adjusts_two_metrics(self) -> None:
        baseline, candidate = self.measurements()
        result = paired_comparison(baseline, candidate, replicates=500, seed=19)
        self.assertIsInstance(result, PairedComparison)
        assert isinstance(result, PairedComparison)
        self.assertEqual((result.clusters, result.pairs), (3, 6))
        self.assertAlmostEqual(result.rate_difference, 0.0833333333333)
        self.assertAlmostEqual(result.mean_difference, -0.1666666666667)
        self.assertEqual(result.bootstrap_seed, 19)
        self.assertIn("sign-flip", result.p_value_method)
        self.assertGreaterEqual(result.rate_adjusted_p_value, result.rate_p_value)
        self.assertGreaterEqual(result.mean_adjusted_p_value, result.mean_p_value)
        self.assertEqual(result, paired_comparison(baseline, candidate, replicates=500, seed=19))

    def test_missing_or_unequal_repeat_is_reported_and_not_dropped(self) -> None:
        baseline, candidate = self.measurements()
        candidate.pop(1)
        result = paired_comparison(baseline, candidate, replicates=100)
        self.assertIsInstance(result, NotEnoughData)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.MISSING_PAIRS)
        self.assertEqual(result.number_needed, 1)
        self.assertEqual(len(result.missing), 1)
        self.assertIn("baseline pair", result.detail)

    def test_identical_cluster_effects_and_one_cluster_are_refused(self) -> None:
        baseline, candidate = self.measurements()
        for index, item in enumerate(candidate):
            baseline_item = baseline[index]
            candidate[index] = Measurement(
                item.scenario,
                item.agent,
                item.seed,
                item.repeat,
                baseline_item.rate,
                baseline_item.value + 1,
            )
        result = paired_comparison(baseline, candidate, replicates=100)
        self.assertIsInstance(result, NotEnoughData)
        assert isinstance(result, NotEnoughData)
        self.assertEqual(result.reason, RefusalReason.NO_VARIANCE)

        one_baseline = [Measurement("s1", "a1", 1, 0, 0, 1)]
        one_candidate = [Measurement("s1", "a1", 1, 0, 1, 2)]
        result = paired_comparison(one_baseline, one_candidate, replicates=100)
        self.assertEqual(result.reason, RefusalReason.TOO_FEW_CLUSTERS)
        self.assertFalse(hasattr(result, "mean_difference"))

    def test_measurement_rejects_non_finite_values(self) -> None:
        with self.assertRaises(ValueError):
            Measurement("s", "a", 1, 0, math.nan, 1)
        with self.assertRaises(ValueError):
            Measurement("s", "a", 1, 0, 0, math.inf)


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

        self.assertEqual(repeats_to_rule_out_failure_rate(0.1), 29)
        self.assertGreater(
            repeats_for_proportion_precision(0.01), repeats_for_proportion_precision(0.05)
        )
        self.assertEqual(repeats_for_mean_precision(0, 0.1), 1)
        self.assertEqual(repeats_for_mean_precision(1, 1, confidence=0.95), 4)

    def test_sample_helper_rejects_invalid_limits(self) -> None:
        for call in (
            lambda: repeats_to_rule_out_failure_rate(0),
            lambda: repeats_for_proportion_precision(math.nan),
            lambda: repeats_for_mean_precision(-1, 0.1),
        ):
            with self.assertRaises(ValueError):
                call()


if __name__ == "__main__":
    unittest.main()
