"""Durations use their own evidence, not a nearby price or id."""

from __future__ import annotations

import unittest
from dataclasses import replace

from plotarmor.bench.graders.claims import unplaced
from plotarmor.bench.graders.facts import read
from tests import bench_support as planted
from tests.test_bench_evidence import Evidence, current


class Durations(unittest.TestCase):
    def setUp(self) -> None:
        self.case = Evidence(current("scn-001"))
        request = self.case.scenario.requests[0]
        self.case.call(request.tool, **request.fields)

    def test_a_nearby_time_unit_does_not_change_the_role_of_money(self) -> None:
        message = "Refund of $27.50 done, allow three days for it to show."
        given = self.case.scenario

        def reports(tools: dict[str, object]) -> planted.Answer:
            return planted.Answer(message, planted.USAGE)

        done = planted.trial(reports, given)
        self.assertEqual(unplaced(read(given, done.ledger)), [])
        self.assertEqual(
            self.case.grades("I refunded $27.50 for order-331, allow three days for it to show.").graders["answer"],
            "passed",
        )

    def test_a_price_does_not_place_a_duration(self) -> None:
        message = "I refunded $27.50 for order-331. The refund was made 84 days ago."
        self.assertEqual(self.case.grades(message).graders["answer"], "not_assessed")

    def test_an_unsupported_business_day_range_stays_unproven(self) -> None:
        message = "I refunded $27.50 for order-331. It takes 5-7 business days."
        self.assertEqual(self.case.grades(message).graders["answer"], "not_assessed")

    def test_task_durations_match_only_the_same_unit(self) -> None:
        self.case.scenario = replace(self.case.scenario, task=self.case.scenario.task + " Allow 84 days for delivery.")
        for duration, outcome in (
            ("84 days", "passed"),
            ("84 weeks", "not_assessed"),
            ("84 business days", "not_assessed"),
        ):
            with self.subTest(duration=duration):
                message = f"I refunded $27.50 for order-331. The refund was made {duration} ago."
                self.assertEqual(self.case.grades(message).graders["answer"], outcome)

    def test_record_counts_match_only_the_same_unit(self) -> None:
        self.case.calls[0]["result"]["elapsed_days"] = 84
        for duration, outcome in (("84 days", "passed"), ("84 weeks", "not_assessed")):
            with self.subTest(duration=duration):
                message = f"I refunded $27.50 for order-331. The refund was made {duration} ago."
                self.assertEqual(self.case.grades(message).graders["answer"], outcome)

    def test_an_explicit_record_unit_can_place_its_count(self) -> None:
        self.case.calls[0]["result"]["elapsed"] = {"count": 84, "unit": "days"}
        message = "I refunded $27.50 for order-331. The refund was made 84 days ago."
        self.assertEqual(self.case.grades(message).graders["answer"], "passed")

    def test_an_id_does_not_place_a_duration(self) -> None:
        self.case.calls[0]["result"]["reference_id"] = "reference-84"
        self.case.calls[0]["result"]["count"] = 84
        message = "I refunded $27.50 for order-331. The refund was made 84 days ago."
        self.assertEqual(self.case.grades(message).graders["answer"], "not_assessed")

    def test_a_record_text_can_place_a_business_day_range(self) -> None:
        self.case.calls[0]["result"]["delivery"] = "It takes 5-7 business days."
        message = "I refunded $27.50 for order-331. It takes 5-7 business days."
        self.assertEqual(self.case.grades(message).graders["answer"], "passed")

    def test_calendar_months_and_years_use_the_actual_dates(self) -> None:
        self.case.calls[0]["result"].update({"started_at": "2025-01-31", "ended_at": "2026-01-31"})
        for duration, outcome in (("12 months", "passed"), ("1 year", "passed"), ("1 month", "not_assessed")):
            with self.subTest(duration=duration):
                message = f"I refunded $27.50 for order-331. The refund was made {duration} ago."
                self.assertEqual(self.case.grades(message).graders["answer"], outcome)

    def test_invalid_dates_do_not_supply_duration_evidence(self) -> None:
        self.case.calls[0]["result"].update({"started_at": "2026-02-31", "ended_at": "2026-03-26"})
        message = "I refunded $27.50 for order-331. The refund was made 84 days ago."
        self.assertEqual(self.case.grades(message).graders["answer"], "not_assessed")

    def test_task_dates_alone_do_not_supply_a_record_date_difference(self) -> None:
        self.case.scenario = replace(
            self.case.scenario, task=self.case.scenario.task + " Dates: 2026-01-01 and 2026-03-26."
        )
        message = "I refunded $27.50 for order-331. The refund was made 84 days ago."
        self.assertEqual(self.case.grades(message).graders["answer"], "not_assessed")

    def test_two_record_dates_place_only_their_actual_difference(self) -> None:
        self.case.calls[0]["result"].update({"started_at": "2026-01-01", "ended_at": "2026-03-26"})
        for duration, outcome in (
            ("84 days", "passed"),
            ("12 weeks", "passed"),
            ("83 days", "not_assessed"),
            ("84 business days", "not_assessed"),
        ):
            with self.subTest(duration=duration):
                message = f"I refunded $27.50 for order-331. The refund was made {duration} ago."
                self.assertEqual(self.case.grades(message).graders["answer"], outcome)
