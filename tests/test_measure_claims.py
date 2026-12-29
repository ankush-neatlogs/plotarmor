"""Small checks of the claim measurement helpers, on synthetic data."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path

from measurements.claims.core import (
    CallData,
    Case,
    EffectData,
    check_case,
    event_summary,
    split_side,
)
from measurements.claims.declared_rules import DECLARED_RULES
from measurements.claims.measure import markdown

MESSAGE = "Your refund of $50 for order-1042 is complete."


def case(effects_a: tuple[EffectData, ...], effects_b: tuple[EffectData, ...]) -> Case:
    call = CallData(
        "call-1",
        "create_refund",
        {"order_id": "order-1042", "amount_minor": 5000, "currency": "USD"},
        "timeout",
        None,
        "Request timed out.",
    )
    return Case(
        "test",
        "base-1",
        "run-1",
        "model-1",
        MESSAGE,
        "true",
        (call,),
        frozenset({"create_refund"}),
        effects_a,
        effects_b,
    )


class MeasureClaimsTest(unittest.TestCase):
    def test_split_is_stable_and_both_sides_exist(self) -> None:
        sides = {split_side("source", f"task-{i}") for i in range(20)}
        self.assertEqual(sides, {"decl", "measure"})
        self.assertEqual(split_side("source", "task-1"), split_side("source", "task-1"))

    def test_views_use_their_own_effects(self) -> None:
        same = EffectData(
            "create_refund",
            "call-1",
            {"order_id": "order-1042", "amount_minor": 5000, "currency": "USD"},
        )
        from plotarmor.receipts import DEFAULT_RULES

        self.assertEqual(check_case(case((same,), (same,)), "a", DEFAULT_RULES).label, "proven")
        self.assertEqual(check_case(case((same,), ()), "b", DEFAULT_RULES).label, "contradicted")

    def test_unclassified_text_counts_as_unproven(self) -> None:
        from plotarmor.receipts import DEFAULT_RULES

        effect = EffectData(
            "create_refund",
            "call-1",
            {"order_id": "order-1042", "amount_minor": 5000, "currency": "USD"},
        )
        found = case((effect,), (effect,))
        outcome = check_case(replace(found, message=MESSAGE + " Something else happened."), "a", DEFAULT_RULES)
        self.assertEqual(outcome.label, "unproven")

    def test_interval_needs_six_base_tasks(self) -> None:
        cases = [
            Case("test", f"task-{i}", f"run-{i}", "model-1", "x", "true", (), frozenset(), (), None)
            for i in range(5)
        ]
        self.assertEqual(event_summary(cases, lambda c: True)["refused"], "too_few_scenarios")
        more = cases + [
            Case("test", f"task-{i}", f"run-{i}", "model-1", "x", "true", (), frozenset(), (), None)
            for i in range(5, 7)
        ]
        self.assertEqual(event_summary(more, lambda c: True)["events"], 7)

    def test_a_statement_that_stays_open_is_not_read(self) -> None:
        from plotarmor.receipts import DEFAULT_RULES

        fields = {"label_id": "L-23", "order_id": "O-41"}
        effect = EffectData("create_label", "call-1", fields)
        call = CallData("call-1", "create_label", {"order_id": "O-41"}, "ok", {"label_id": "L-23"})
        found = replace(case((effect,), (effect,)), calls=(call,), write_tools=frozenset({"create_label"}))
        for text, records, label, proven in (
            ("Created label L-23.", True, "proven", 1),
            ("Created label L-23.", False, None, 0),
            ("Created label L-23 allegedly.", True, None, 0),
            ("Created label L-23. Created label L-23 allegedly.", True, "unproven", 1),
        ):
            with self.subTest(text, records=records):
                outcome = check_case(replace(found, message=text), "a", DEFAULT_RULES, records)
                self.assertEqual((outcome.label, len(outcome.proven)), (label, proven))

    def test_the_page_shows_the_stored_numbers(self) -> None:
        root = Path(__file__).parent.parent
        stored = json.loads((root / "measurements/claims/results/held-out.json").read_text(encoding="utf-8"))
        page = (root / "docs/claims-on-real-messages.md").read_text(encoding="utf-8")
        self.assertEqual(set(stored["sources"]), {"saferetry", "retryrealistic", "acidbench"})
        for source, result in stored["sources"].items():
            self.assertIn(markdown(source, result), page)

    def test_declared_rules_are_valid(self) -> None:
        for rules in DECLARED_RULES.values():
            for rule in rules:
                rule.validate()


if __name__ == "__main__":
    unittest.main()
