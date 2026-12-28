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
    usage_from_events,
)
from plotarmor.schema import (
    AgentVersion,
    Body,
    Decision,
    ErrorInfo,
    Event,
    Mode,
    ModelUsage,
    Payload,
    Plane,
    PriceTable,
    ResultStatus,
    RunContext,
    RunStarted,
    ShieldDecision,
    ToolCall,
    ToolResult,
)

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


def events_of(*bodies: Body) -> list[Event]:
    context = RunContext(
        org_id="org-synthetic",
        project_id="project-synthetic",
        run_id="run-events",
        agent=AgentVersion(name="synthetic-agent", version="1"),
        plane=Plane.BUILD,
        mode=Mode.OBSERVE,
        synthetic=True,
    )
    events = [
        Event(
            "org-synthetic",
            "project-synthetic",
            "run-events",
            1,
            1000,
            RunStarted(context, ()),
        )
    ]
    for seq, body in enumerate(bodies, 2):
        events.append(Event("org-synthetic", "project-synthetic", "run-events", seq, 1000 + seq, body))
    return events


def tool_call(call_id: str, tool: str = "create_refund", model_call_id: str | None = None) -> ToolCall:
    return ToolCall(call_id, tool, "1", Payload.of({}), model_call_id=model_call_id)


def tool_result(call_id: str, status: ResultStatus = ResultStatus.OK) -> ToolResult:
    if status is ResultStatus.OK:
        return ToolResult(call_id, status, 10, result=Payload.of({"ok": True}))
    return ToolResult(call_id, status, 10, error=ErrorInfo("refused", "by shield"))


def model_usage(usage_id: str, model: str, chose: tuple[str, ...] = (), **cost: object) -> ModelUsage:
    return ModelUsage(usage_id, model, chose=chose, **cost)


def table_at_start() -> PriceTable | None:
    schedule = load_synthetic_prices()
    return schedule.at(schedule.entries[0].effective_from_ms)


class UsageEventsTest(unittest.TestCase):
    def test_model_and_tool_usage_are_priced_and_tied_to_the_call(self) -> None:
        events = events_of(
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1",),
                input_tokens=1000,
                output_tokens=200,
                cached_input_tokens=400,
            ),
            model_usage("u2", "synthetic-model-large", input_tokens=100, output_tokens=50),
        )
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertEqual([(i.id, i.kind, i.call_id, i.cost_microusd) for i in items], [
            ("u1", "model", "call-1", 1040),
            ("u2", "model", None, 1050),
            ("tool-call-1", "tool", "call-1", 500),
        ])

    def test_a_turn_that_chose_two_calls_pays_for_neither(self) -> None:
        events = events_of(
            tool_call("call-1", model_call_id="m1"),
            tool_call("call-2", model_call_id="m2"),
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1", "m2"),
                input_tokens=1,
                output_tokens=0,
            ),
        )
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertIsNone(items[0].call_id)

    def test_provider_cost_is_used_when_present(self) -> None:
        events = events_of(
            model_usage("u1", "not-in-table", cost_microusd=777),
            tool_call("call-1"),
            model_usage("u2", "not-in-table", cost_microusd=3),
        )
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertEqual([item.cost_microusd for item in items], [777, 3, 500])

    def test_an_unknown_model_or_tool_price_makes_the_usage_unknown(self) -> None:
        model = events_of(
            tool_call("call-1"),
            model_usage("u1", "not-in-table", input_tokens=1, output_tokens=1),
        )
        self.assertIsNone(usage_from_events(model, table_at_start()))
        tool = events_of(
            tool_call("call-1", tool="unknown_tool"),
            model_usage("u1", "synthetic-model-small", input_tokens=1, output_tokens=0),
        )
        self.assertIsNone(usage_from_events(tool, table_at_start()))
        self.assertIsNone(usage_from_events(model, None))

    def test_answered_and_refused_calls_have_no_tool_cost(self) -> None:
        key = "0" * 64
        events = events_of(
            tool_call("call-1"),
            tool_result("call-1"),
            tool_call("call-2"),
            tool_result("call-2", ResultStatus.REFUSED),
            tool_call("call-3"),
            tool_result("call-3"),
            ShieldDecision("call-1", Decision.REPLAY, True, "already done", key, 1),
            ShieldDecision("call-3", Decision.RUN, True, "new", key, 1),
            model_usage("u1", "synthetic-model-small", cost_microusd=9),
        )
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertEqual([(i.id, i.call_id) for i in items], [
            ("u1", None),
            ("tool-call-3", "call-3"),
        ])

    def test_no_model_turn_means_unknown_usage(self) -> None:
        events = events_of(tool_call("call-1"), tool_result("call-1"))
        self.assertIsNone(usage_from_events(events, table_at_start()))

    def test_event_order_does_not_change_the_usage(self) -> None:
        events = events_of(
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1",),
                input_tokens=10,
                output_tokens=5,
            ),
        )
        expected = usage_from_events(events, table_at_start())
        self.assertEqual(usage_from_events(list(reversed(events)), table_at_start()), expected)
        repeated = [*events, events[-1]]
        with self.assertRaises(ContractError):
            usage_from_events(repeated, table_at_start())


if __name__ == "__main__":
    unittest.main()
