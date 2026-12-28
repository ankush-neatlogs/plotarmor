from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from plotarmor.contract import ContractError
from plotarmor.economics import (
    PriceSchedule,
    load_price_schedule,
    load_synthetic_prices,
    parse_price_schedule,
)
from plotarmor.schema import ModelUsage

TABLE = {
    "version": "synthetic-2026-01-01",
    "models": {
        "synthetic-model-small": {"input": 1000000, "output": 2000000, "cached_input": 100000},
        "synthetic-model-large": {"input": 3000000, "output": 15000000},
    },
    "tool_call_microusd": {"synthetic_tool": 250},
    "schema_version": "plotarmor.prices/v1",
}


def schedule_dict(*entries: tuple[str, dict]) -> dict:
    return {
        "schema_version": "plotarmor.price-schedule/v1",
        "entries": [{"effective_from": day, "table": table} for day, table in entries],
    }


class PriceScheduleTest(unittest.TestCase):
    def test_shipped_schedule_uses_synthetic_names_and_chooses_after_start(self) -> None:
        schedule = load_synthetic_prices()
        self.assertEqual(len(schedule.entries), 1)
        table = schedule.entries[0].table
        self.assertTrue(all(name.startswith("synthetic-model-") for name in table.models))
        started = schedule.entries[0].effective_from_ms
        self.assertIsNone(schedule.at(started - 1))
        self.assertIs(schedule.at(started), table)
        self.assertIs(schedule.at(started + 86_400_000), table)

    def test_loads_a_file_and_chooses_the_latest_entry_that_applies(self) -> None:
        later = dict(TABLE, version="synthetic-2026-06-01")
        data = schedule_dict(("2026-01-01", TABLE), ("2026-06-01", later))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "prices.json")
            path.write_text(json.dumps(data), encoding="utf-8")
            schedule = load_price_schedule(path)
        first, second = schedule.entries
        first_ms, second_ms = first.effective_from_ms, second.effective_from_ms
        self.assertIs(schedule.at(first_ms), first.table)
        self.assertIs(schedule.at(second_ms - 1), first.table)
        self.assertIs(schedule.at(second_ms), second.table)
        self.assertEqual(second.table.version, "synthetic-2026-06-01")

    def test_entries_are_sorted_and_duplicate_dates_are_refused(self) -> None:
        later = dict(TABLE, version="synthetic-2026-06-01")
        schedule = parse_price_schedule(
            schedule_dict(("2026-06-01", later), ("2026-01-01", TABLE))
        )
        self.assertEqual([entry.table.version for entry in schedule.entries], [
            "synthetic-2026-01-01",
            "synthetic-2026-06-01",
        ])
        with self.assertRaises(ContractError):
            parse_price_schedule(schedule_dict(("2026-01-01", TABLE), ("2026-01-01", later)))

    def test_unknown_model_and_missing_tokens_are_unknown_not_zero(self) -> None:
        table = load_synthetic_prices().entries[0].table
        self.assertIsNone(table.cost_of(ModelUsage("u", "not-in-table", 100, 100)))
        self.assertIsNone(table.cost_of(ModelUsage("u", "synthetic-model-small", None, 100)))
        self.assertIsNone(table.cost_of(ModelUsage("u", "synthetic-model-small", 100, None)))
        self.assertIsNone(
            table.cost_of(ModelUsage("u", "synthetic-model-small", 10, 1, cached_input_tokens=11))
        )
        self.assertEqual(table.cost_of(ModelUsage("u", "synthetic-model-small", 1, 0)), 1)
        self.assertEqual(
            table.cost_of(
                ModelUsage("u", "synthetic-model-small", 1000, 200, cached_input_tokens=400)
            ),
            1040,
        )
        self.assertEqual(table.cost_of(ModelUsage("u", "synthetic-model-large", 1, 0)), 3)

    def test_invalid_files_are_refused_at_the_boundary(self) -> None:
        bad_cases = [
            {"schema_version": "plotarmor.price-schedule/v2", "entries": []},
            {"schema_version": "plotarmor.price-schedule/v1", "entries": []},
            schedule_dict(("2026-01-01", TABLE)) | {"extra": 1},
            schedule_dict(("2026-1-1", TABLE)),
            schedule_dict(("2026-02-30", TABLE)),
            schedule_dict(("1969-12-31", TABLE)),
        ]
        for data in bad_cases:
            with self.subTest(data=data):
                with self.assertRaises(ContractError):
                    parse_price_schedule(data)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "bad.json")
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(ContractError):
                load_price_schedule(path)
        self.assertIsInstance(load_synthetic_prices(), PriceSchedule)


if __name__ == "__main__":
    unittest.main()
