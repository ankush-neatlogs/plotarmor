import unittest

from plotarmor.stats import (
    Comparison,
    Direction,
    GateResult,
    HolmAdjustment,
    Interval,
    NotEnoughData,
    RefusalReason,
    Verdict,
    gate,
    holm_adjust,
    paired_difference,
    paired_ratio,
)
from tests.stats_support import NO_HARM, runs


def difference(lower: float, upper: float) -> Interval:
    return Interval((lower + upper) / 2, lower, upper, 0.95, 18, "test", 0.0)


def ratio(lower: float, upper: float) -> Interval:
    return Interval((lower * upper) ** 0.5, lower, upper, 0.95, 18, "test", 1.0)


class GateTest(unittest.TestCase):
    def test_the_gates_of_the_benchmark(self) -> None:
        for name, interval, margin, direction, must_improve, verdict, limit in (
            ("success within 2 points", difference(-0.015, 0.04), 0.02, "higher_is_better", False, "met", -0.02),
            ("success might be worse", difference(-0.05, 0.04), 0.02, "higher_is_better", False, "cannot tell", -0.02),
            ("success shown worse", difference(-0.09, -0.03), 0.02, "higher_is_better", False, "not met", -0.02),
            ("recovery shown better", difference(0.01, 0.2), 0, "higher_is_better", True, "met", 0.0),
            ("recovery unclear", difference(-0.01, 0.2), 0, "higher_is_better", True, "cannot tell", 0.0),
            ("recovery shown worse", difference(-0.2, -0.01), 0, "higher_is_better", True, "not met", 0.0),
            ("stability within 5 points", difference(-0.1, 0.04), 0.05, "lower_is_better", False, "met", 0.05),
            ("stability unclear", difference(-0.1, 0.06), 0.05, "lower_is_better", False, "cannot tell", 0.05),
            ("stability worse", difference(0.06, 0.2), 0.05, "lower_is_better", False, "not met", 0.05),
            ("cost at most 5% higher", ratio(0.98, 1.04), 0.05, "lower_is_better", False, "met", 1.05),
            ("cost unclear", ratio(0.98, 1.07), 0.05, "lower_is_better", False, "cannot tell", 1.05),
            ("cost higher", ratio(1.06, 1.3), 0.05, "lower_is_better", False, "not met", 1.05),
            ("latency at most 10% higher", ratio(1.02, 1.09), 0.10, "lower_is_better", False, "met", 1.10),
            ("harm shown lower", difference(-0.3, -0.01), 0, "lower_is_better", True, "met", 0.0),
        ):
            result = gate(interval, margin, direction, must_improve=must_improve)
            self.assertEqual(result.verdict.value, verdict, name)
            assert result.limit is not None
            self.assertAlmostEqual(result.limit, limit, msg=name)
            self.assertEqual(bool(result), verdict == "met", name)
            self.assertIsNone(result.refusal)

    def test_an_end_on_the_limit_meets_a_margin_but_is_not_an_improvement(self) -> None:
        self.assertIs(gate(difference(-0.02, 0.1), 0.02, "higher_is_better").verdict, Verdict.MET)
        self.assertIs(gate(difference(-0.1, 0.05), 0.05, "lower_is_better").verdict, Verdict.MET)
        self.assertIs(gate(difference(0.0, 0.1), 0, "higher_is_better", must_improve=True).verdict, Verdict.CANNOT_TELL)
        self.assertIs(gate(difference(-0.1, 0.0), 0, "higher_is_better", must_improve=True).verdict, Verdict.NOT_MET)
        self.assertIs(gate(difference(-0.1, 0.0), 0, "lower_is_better", must_improve=True).verdict, Verdict.CANNOT_TELL)
        self.assertIs(gate(difference(0.0, 0.1), 0, "lower_is_better", must_improve=True).verdict, Verdict.NOT_MET)

    def test_a_refusal_cannot_tell_and_only_met_is_true(self) -> None:
        refusal = paired_difference(runs(NO_HARM), runs(NO_HARM))
        assert isinstance(refusal, NotEnoughData)
        result = gate(refusal, 0.02, Direction.HIGHER_IS_BETTER)
        self.assertIsInstance(result, GateResult)
        self.assertEqual((result.verdict, result.limit, result.refusal), (Verdict.CANNOT_TELL, None, refusal))
        self.assertEqual(result.refusal.reason, RefusalReason.NO_SPREAD)  # type: ignore[union-attr]
        self.assertTrue(result.reason.startswith("Not assessed: All 18 scenarios give the same value"))
        self.assertFalse(result)
        self.assertFalse(gate(difference(-0.09, -0.03), 0.02, "higher_is_better"))
        self.assertTrue(gate(difference(0.0, 0.03), 0.02, "higher_is_better"))

    def test_the_reason_names_the_interval_and_the_limit(self) -> None:
        self.assertEqual(
            gate(ratio(0.98, 1.04), 0.05, "lower_is_better").reason, "The whole 95% interval 0.98 to 1.04 is at most 1.05."
        )
        self.assertEqual(
            gate(difference(-0.09, -0.03), 0.02, "higher_is_better").reason,
            "No value in the 95% interval -0.09 to -0.03 is at least -0.02.",
        )
        self.assertEqual(
            gate(difference(-0.01, 0.2), 0, "higher_is_better", must_improve=True).reason,
            "The 95% interval -0.01 to 0.2 is partly above 0 and partly not. More scenarios would narrow it.",
        )

    def test_a_comparison_can_be_given_as_it_is(self) -> None:
        before = runs([[10 + s, 12 + s] for s in range(18)])
        after = runs([[10 + s + (s % 3) * 0.1, 12 + s] for s in range(18)])
        cost = paired_ratio(before, after)
        assert isinstance(cost, Comparison)
        result = gate(cost, 0.05, "lower_is_better")
        self.assertEqual((result.verdict, result.limit), (Verdict.MET, 1.05))
        self.assertEqual(result, gate(cost.interval, 0.05, "lower_is_better"))

    def test_wrong_arguments_are_an_error(self) -> None:
        interval = difference(-0.1, 0.1)
        for margin, direction, must_improve in (
            (-0.02, "higher_is_better", False),
            (float("nan"), "higher_is_better", False),
            (0.02, "at_least", False),
            (0.02, "higher_is_better", True),
        ):
            with self.assertRaises(ValueError):
                gate(interval, margin, direction, must_improve=must_improve)
        with self.assertRaises(TypeError):
            gate((-0.1, 0.1), 0.02, "higher_is_better")  # type: ignore[arg-type]


class HolmTest(unittest.TestCase):
    def test_matches_the_step_down_method(self) -> None:
        # Holm, Scandinavian Journal of Statistics 6(2), 1979. The values are those of p.adjust(p, "holm") in R.
        result = holm_adjust({"success": 0.01, "cost": 0.04, "latency": 0.03})
        self.assertEqual(result, HolmAdjustment(("success", "cost", "latency"), {"success": 0.03, "cost": 0.06, "latency": 0.06}))
        five = holm_adjust({"a": 0.05, "b": 0.01, "c": 0.04, "d": 0.02, "e": 0.03}).adjusted
        for name, expected in (("a", 0.09), ("b", 0.05), ("c", 0.09), ("d", 0.08), ("e", 0.09)):
            self.assertAlmostEqual(five[name], expected)

    def test_names_the_method_and_the_family_and_never_exceeds_one(self) -> None:
        result = holm_adjust({"success": 0.6, "cost": 0.5})
        self.assertEqual((result.method, result.family), ("Holm step-down", ("success", "cost")))
        self.assertEqual(result.adjusted, {"success": 1.0, "cost": 1.0})
        self.assertEqual(holm_adjust({"only": 0.04}).adjusted, {"only": 0.04})
        self.assertEqual(holm_adjust({}).family, ())

    def test_a_value_that_is_not_a_p_value_is_an_error(self) -> None:
        for value in (-0.1, 1.1, float("nan"), None, True):
            with self.assertRaises(ValueError):
                holm_adjust({"success": value})  # type: ignore[dict-item]


if __name__ == "__main__":
    unittest.main()
