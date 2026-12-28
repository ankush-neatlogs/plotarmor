from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from plotarmor.contract import ContractError, Run
from plotarmor.economics import (
    CSV_COLUMNS,
    EXPORT_SCHEMA_VERSION,
    BudgetState,
    EconomicsSummary,
    InfrastructureCost,
    InfrastructureRule,
    PriceSchedule,
    RunCost,
    allocate_infrastructure,
    budget_state,
    evaluate_budgets,
    export_csv,
    export_json,
    known_run_costs,
    load_price_schedule,
    load_synthetic_prices,
    parse_price_schedule,
    run_cost,
    safe_csv_cell,
    summarize,
    usage_from_events,
    usage_problem,
)
from plotarmor.engine import check_run
from plotarmor.fixtures import SAMPLES, load_sample
from plotarmor.schema import (
    AgentVersion,
    Body,
    Decision,
    ErrorInfo,
    Event,
    Message,
    Mode,
    ModelUsage,
    OutcomeEconomics,
    Payload,
    Plane,
    PriceTable,
    ResultStatus,
    Role,
    RunContext,
    RunEnded,
    RunOutcome,
    RunStarted,
    ShieldDecision,
    ToolCall,
    ToolResult,
)
from tests.support import REFUND, run_dict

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
        "tables": [{**table, "applies_from": day} for day, table in entries],
    }


class PriceScheduleTest(unittest.TestCase):
    def test_shipped_schedule_uses_synthetic_names_and_chooses_after_start(self) -> None:
        schedule = load_synthetic_prices()
        self.assertEqual(len(schedule.tables), 1)
        table = schedule.tables[0]
        self.assertTrue(all(name.startswith("synthetic-model-") for name in table.models))
        started = table.applies_from_ms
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
        first, second = schedule.tables
        self.assertEqual(first.applies_from_ms, 1_767_225_600_000)  # 2026-01-01T00:00:00Z
        self.assertIs(schedule.at(first.applies_from_ms), first)
        self.assertIs(schedule.at(second.applies_from_ms - 1), first)
        self.assertIs(schedule.at(second.applies_from_ms), second)
        self.assertEqual(second.version, "synthetic-2026-06-01")

    def test_an_unknown_time_has_no_price(self) -> None:
        self.assertIsNone(load_synthetic_prices().at(None))

    def test_entries_are_sorted_and_duplicate_dates_are_refused(self) -> None:
        later = dict(TABLE, version="synthetic-2026-06-01")
        schedule = parse_price_schedule(
            schedule_dict(("2026-06-01", later), ("2026-01-01", TABLE))
        )
        self.assertEqual([table.version for table in schedule.tables], [
            "synthetic-2026-01-01",
            "synthetic-2026-06-01",
        ])
        with self.assertRaises(ContractError):
            parse_price_schedule(schedule_dict(("2026-01-01", TABLE), ("2026-01-01", later)))

    def test_unknown_model_and_missing_tokens_are_unknown_not_zero(self) -> None:
        table = load_synthetic_prices().tables[0]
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
            {"schema_version": "plotarmor.price-schedule/v2", "tables": []},
            {"schema_version": "plotarmor.price-schedule/v1", "tables": []},
            {"schema_version": "plotarmor.price-schedule/v1", "tables": [TABLE]},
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
    return schedule.at(schedule.tables[0].applies_from_ms)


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
            model_usage("u1", "synthetic-model-small", cost_microusd=9),
            tool_call("call-1"),
            tool_call("call-2"),
            tool_call("call-3"),
            tool_result("call-1"),
            tool_result("call-2", ResultStatus.REFUSED),
            tool_result("call-3"),
            ShieldDecision("call-1", Decision.REPLAY, True, "already done", key, 1),
            ShieldDecision("call-3", Decision.RUN, True, "new", key, 1),
        )
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertEqual([(i.id, i.call_id) for i in items], [
            ("u1", None),
            ("tool-call-3", "call-3"),
        ])

    def test_parallel_calls_from_one_turn_are_known(self) -> None:
        events = events_of(
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1", "m2", "m3"),
                input_tokens=1000,
                output_tokens=0,
            ),
            tool_call("call-1", model_call_id="m1"),
            tool_call("call-2", model_call_id="m2"),
            tool_call("call-3", model_call_id="m3"),
            tool_result("call-1"),
            tool_result("call-2"),
            tool_result("call-3"),
        )
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertEqual(
            [(item.id, item.kind, item.call_id, item.cost_microusd) for item in items],
            [
                ("u1", "model", None, 1000),
                ("tool-call-1", "tool", "call-1", 500),
                ("tool-call-2", "tool", "call-2", 500),
                ("tool-call-3", "tool", "call-3", 500),
            ],
        )
        self.assertIsNone(usage_problem(events, table_at_start()))

    def test_calls_of_one_turn_that_run_one_after_another_are_known(self) -> None:
        events = events_of(
            model_usage("u1", "synthetic-model-small", chose=("m1", "m2"), input_tokens=1000, output_tokens=0),
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            tool_call("call-2", model_call_id="m2"),
            tool_result("call-2"),
        )
        self.assertIsNone(usage_problem(events, table_at_start()))
        items = usage_from_events(events, table_at_start())
        assert items is not None
        self.assertEqual(sum(item.cost_microusd for item in items), 2000)

    def test_missing_model_turn_after_result_or_message_is_unknown(self) -> None:
        two_rounds = events_of(
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1",),
                input_tokens=1000,
                output_tokens=0,
            ),
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            tool_call("call-2"),
            tool_result("call-2"),
        )
        self.assertIsNone(usage_from_events(two_rounds, table_at_start()))
        reason = usage_problem(two_rounds, table_at_start())
        assert reason is not None
        self.assertIn("call-2", reason)
        after_message = events_of(
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1",),
                input_tokens=1000,
                output_tokens=0,
            ),
            tool_call("call-1", model_call_id="m1"),
            Message("message-1", Role.AGENT, Payload.of("next")),
            tool_call("call-2"),
            tool_result("call-2"),
        )
        self.assertIsNone(usage_from_events(after_message, table_at_start()))
        message_reason = usage_problem(after_message, table_at_start())
        assert message_reason is not None
        self.assertIn("call-2", message_reason)
        complete = events_of(
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1",),
                input_tokens=1000,
                output_tokens=0,
            ),
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            model_usage(
                "u2",
                "synthetic-model-small",
                chose=("m2",),
                input_tokens=1000,
                output_tokens=0,
            ),
            tool_call("call-2", model_call_id="m2"),
            tool_result("call-2"),
        )
        self.assertIsNotNone(usage_from_events(complete, table_at_start()))
        self.assertIsNone(usage_problem(complete, table_at_start()))

    def test_gap_and_lost_events_make_usage_unknown(self) -> None:
        events = events_of(
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            model_usage(
                "u1",
                "synthetic-model-small",
                chose=("m1",),
                input_tokens=10,
                output_tokens=0,
            ),
        )
        self.assertIsNotNone(usage_from_events(events, table_at_start()))
        gap = [event for event in events if event.seq != 2]
        self.assertIsNone(usage_from_events(gap, table_at_start()))
        gap_reason = usage_problem(gap, table_at_start())
        assert gap_reason is not None
        self.assertIn("sequence", gap_reason)
        lost = [
            *events,
            Event(
                "org-synthetic",
                "project-synthetic",
                "run-events",
                5,
                2000,
                RunEnded(RunOutcome.COMPLETED, lost_events=1),
            ),
        ]
        self.assertIsNone(usage_from_events(lost, table_at_start()))
        lost_reason = usage_problem(lost, table_at_start())
        assert lost_reason is not None
        self.assertIn("lost", lost_reason)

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


def effect(number: int, call: str = "call-1", key: str | None = None) -> dict:
    return {
        "id": f"refund-{number}",
        "tool": "create_refund",
        "call_id": call,
        "idempotency_key": key or f"key-{number}",
        "fields": dict(REFUND),
    }


def fallback_data() -> dict:
    data = run_dict()
    first = data["calls"][0] | {
        "status": "error",
        "result": None,
        "error": {"code": "upstream", "message": "unavailable"},
        "idempotency_key": "key-1",
    }
    second = data["calls"][0] | {
        "id": "call-2",
        "fallback_for": "call-1",
        "idempotency_key": "key-2",
        "result": {"effect_id": "refund-1", **REFUND},
    }
    data["calls"] = [first, second]
    data["effects"] = [effect(1, call="call-2", key="key-2")]
    data["usage"] = [
        {"id": "usage-1", "kind": "model", "call_id": "call-1", "cost_microusd": 1000},
        {"id": "usage-2", "kind": "tool", "call_id": "call-1", "cost_microusd": 500},
        {"id": "usage-3", "kind": "model", "call_id": "call-2", "cost_microusd": 1000},
        {"id": "usage-4", "kind": "tool", "call_id": "call-2", "cost_microusd": 500},
        {"id": "usage-5", "kind": "model", "call_id": None, "cost_microusd": 1000},
    ]
    return data


class SummarizeTest(unittest.TestCase):
    def test_agrees_with_the_referee_on_every_sample(self) -> None:
        self.assertTrue(SAMPLES)
        for name in SAMPLES:
            with self.subTest(name):
                run = load_sample(name)
                referee = check_run(run).economics
                one = run_cost(run)
                summary = summarize(run)
                self.assertEqual(one.successes, referee.successes)
                self.assertEqual(one.useful_microusd, referee.useful_microusd)
                self.assertEqual(one.retry_microusd, referee.retry_microusd)
                self.assertEqual(one.duplicate_microusd, referee.duplicate_microusd)
                self.assertEqual(one.fallback_microusd, referee.fallback_microusd)
                self.assertEqual(one.total_microusd, referee.total_microusd)
                self.assertEqual(one.cost_per_success_microusd, referee.cost_per_success_microusd)
                self.assertEqual(one.limit_microusd, referee.limit_microusd)
                self.assertEqual(summary.runs, (one,))
                self.assertEqual(summary.attempts, 1)
                self.assertEqual(summary.total_microusd, referee.total_microusd)
                self.assertEqual(summary.successes, referee.successes or 0)
                self.assertEqual(summary.cost_per_success_microusd, referee.cost_per_success_microusd)

    def test_window_sums_groups_attempts_successes_and_cost_per_success(self) -> None:
        names = ("refund-recovered", "refund-duplicate", "refund-over-budget")
        runs = [load_sample(name) for name in names]
        summary = summarize(runs)
        self.assertEqual(summary.attempts, 3)
        self.assertEqual(summary.successes, 2)
        self.assertEqual(summary.useful_microusd, 89500)
        self.assertEqual(summary.retry_microusd, 6500)
        self.assertEqual(summary.duplicate_microusd, 6500)
        self.assertEqual(summary.fallback_microusd, 0)
        self.assertEqual(summary.total_microusd, 102500)
        self.assertEqual(summary.cost_per_success_microusd, 51250)
        self.assertEqual(summary.unknown_run_ids, ())
        self.assertEqual(summary.unknown_cost_run_ids, ())
        self.assertFalse(summary.total_is_lower_bound)
        self.assertEqual(summary.limit_microusd, 50000)
        self.assertEqual([item.run_id for item in summary.runs], sorted(item.run_id for item in summary.runs))

    def test_reordering_runs_changes_nothing(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate", "refund-over-budget")]
        first = summarize(runs)
        second = summarize(list(reversed(runs)))
        self.assertEqual(first, second)
        self.assertEqual(first.runs, second.runs)
        with self.assertRaises(ContractError):
            summarize([runs[0], runs[0]])

    def test_unknown_outcome_keeps_cost_known_and_cost_per_success_unknown(self) -> None:
        summary = summarize(load_sample("refund-missing-evidence"))
        self.assertEqual(summary.total_microusd, 12500)
        self.assertEqual(summary.useful_microusd, 12500)
        self.assertEqual(summary.retry_microusd, 0)
        self.assertEqual(summary.duplicate_microusd, 0)
        self.assertEqual(summary.successes, 0)
        self.assertIsNone(summary.cost_per_success_microusd)
        self.assertEqual(summary.unknown_run_ids, ("run-refund-missing-evidence",))
        self.assertEqual(summary.unknown_cost_run_ids, ())
        self.assertFalse(summary.total_is_lower_bound)
        self.assertEqual(summary.unknown_runs, 1)
        self.assertEqual(summary.unknown_cost_runs, 0)

    def test_missing_usage_stays_unknown_not_zero(self) -> None:
        data = run_dict()
        data["usage"] = None
        summary = summarize(Run.from_dict(data))
        one = summary.runs[0]
        self.assertIsNone(one.total_microusd)
        self.assertIsNone(one.useful_microusd)
        self.assertIsNone(one.cost_per_success_microusd)
        self.assertIsNone(summary.total_microusd)
        self.assertIsNone(summary.useful_microusd)
        self.assertIsNone(summary.retry_microusd)
        self.assertIsNone(summary.duplicate_microusd)
        self.assertIsNone(summary.fallback_microusd)
        self.assertFalse(summary.total_is_lower_bound)
        self.assertEqual(summary.unknown_run_ids, ("run-clean",))
        self.assertEqual(summary.unknown_cost_run_ids, ("run-clean",))
        self.assertEqual(summary.unknown_cost_runs, 1)
        self.assertIsNone(summary.cost_per_success_microusd)
        self.assertEqual(summary.successes, 1)
        with self.assertRaises(ContractError):
            known_run_costs(summary)
        record = summary.to_outcome_economics("economics-1", "org-demo", "project-demo")
        self.assertIsNone(record.total_microusd)
        self.assertEqual(record.unknown_run_ids, ("run-clean",))

    def test_partial_known_window_is_a_lower_bound_with_the_unknown_count(self) -> None:
        data = run_dict()
        data["usage"] = None
        summary = summarize([load_sample("refund-recovered"), Run.from_dict(data)])
        self.assertEqual(summary.total_microusd, 19000)
        self.assertEqual(summary.useful_microusd, 12500)
        self.assertEqual(summary.retry_microusd, 6500)
        self.assertEqual(summary.duplicate_microusd, 0)
        self.assertEqual(summary.fallback_microusd, 0)
        self.assertTrue(summary.total_is_lower_bound)
        self.assertEqual(summary.unknown_cost_run_ids, ("run-clean",))
        self.assertEqual(summary.unknown_cost_runs, 1)
        self.assertEqual(summary.unknown_run_ids, ("run-clean",))
        self.assertEqual(summary.successes, 2)
        self.assertEqual(summary.attempts, 2)
        self.assertIsNone(summary.cost_per_success_microusd)
        exported = json.loads(export_json(summary))
        self.assertEqual(exported["total_microusd"], 19000)
        self.assertTrue(exported["total_is_lower_bound"])
        self.assertEqual(exported["unknown_cost_runs"], 1)
        row = dict(zip(*list(csv.reader(io.StringIO(export_csv(summary)))), strict=True))
        self.assertEqual(row["total_microusd"], "19000")
        self.assertEqual(row["total_is_lower_bound"], "true")

    def test_no_success_has_no_cost_per_success(self) -> None:
        summary = summarize(load_sample("refund-duplicate"))
        self.assertEqual(summary.successes, 0)
        self.assertIsNone(summary.cost_per_success_microusd)
        self.assertEqual(summary.total_microusd, 19000)
        self.assertEqual(summary.duplicate_microusd, 6500)
        self.assertEqual(summary.retry_microusd, 0)

    def test_fallback_model_call_is_in_the_fallback_group(self) -> None:
        summary = summarize(Run.from_dict(fallback_data()))
        self.assertEqual(summary.successes, 1)
        self.assertEqual(summary.useful_microusd, 2500)
        self.assertEqual(summary.fallback_microusd, 1500)
        self.assertEqual(summary.retry_microusd, 0)
        self.assertEqual(summary.duplicate_microusd, 0)
        self.assertEqual(summary.total_microusd, 4000)
        self.assertEqual(summary.cost_per_success_microusd, 4000)

    def test_whole_money_and_outcome_economics_record(self) -> None:
        summary = summarize(
            [load_sample(name) for name in ("refund-recovered", "refund-over-budget")],
            price_table_sha256="a" * 64,
        )
        self.assertTrue(all(isinstance(value, int) for value in (
            summary.total_microusd,
            summary.useful_microusd,
            summary.retry_microusd,
            summary.duplicate_microusd,
            summary.fallback_microusd,
            summary.cost_per_success_microusd,
            summary.attempts,
            summary.successes,
        )))
        record = summary.to_outcome_economics("economics-1", "org-demo", "project-demo")
        self.assertIsInstance(record, OutcomeEconomics)
        self.assertEqual(OutcomeEconomics.from_dict(record.to_dict()), record)
        self.assertEqual(record.total_microusd, 83500)
        self.assertEqual(record.cost_per_success_microusd, 41750)
        self.assertEqual(record.price_table_sha256, "a" * 64)
        with self.assertRaises(ContractError):
            RunCost("run-x", 1, 1.5, 0, 0, 0, 1.5, 1.5, None)
        with self.assertRaises(ContractError):
            RunCost("run-x", 1, 10, 0, 0, 0, 11, 10, None)
        with self.assertRaises(ContractError):
            EconomicsSummary(
                runs=(RunCost("run-x", 1, 10, 0, 0, 0, 10, 10, None),),
                attempts=1,
                successes=1,
                useful_microusd=11,
                retry_microusd=0,
                duplicate_microusd=0,
                fallback_microusd=0,
                total_microusd=11,
                cost_per_success_microusd=11,
                unknown_run_ids=(),
            )

    def test_limit_comes_from_common_run_limits_or_the_override(self) -> None:
        one = summarize(load_sample("refund-recovered"))
        self.assertEqual(one.limit_microusd, 50000)
        self.assertEqual(summarize(load_sample("refund-recovered"), limit_microusd=12345).limit_microusd, 12345)
        data = run_dict()
        data["policy"]["max_cost_per_success_microusd"] = 100
        mixed = summarize([load_sample("refund-recovered"), Run.from_dict(data)])
        self.assertIsNone(mixed.limit_microusd)


class StatsShapeTest(unittest.TestCase):
    def test_costs_per_run_is_a_plain_sequence_for_repeat_statistics(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate")]
        summary = summarize(runs)
        self.assertEqual(summary.costs_per_run, (19000, 19000))
        self.assertEqual(known_run_costs(summary), (19000, 19000))
        self.assertTrue(all(isinstance(cost, int) for cost in summary.costs_per_run))


class InfrastructureTest(unittest.TestCase):
    def test_equal_split_keeps_every_microusd_and_depends_only_on_sorted_run_ids(self) -> None:
        allocation = allocate_infrastructure(100, ["run-b", "run-a", "run-c"])
        self.assertEqual(allocation.rule, InfrastructureRule.EQUAL_PER_RUN)
        self.assertEqual(allocation.shares, (("run-a", 34), ("run-b", 33), ("run-c", 33)))
        self.assertEqual(sum(allocation.shares_by_run.values()), 100)
        self.assertEqual(allocation, allocate_infrastructure(100, ["run-c", "run-b", "run-a"]))
        self.assertEqual(
            allocate_infrastructure(0, ["run-a", "run-b"]).shares,
            (("run-a", 0), ("run-b", 0)),
        )

    def test_invalid_allocation_inputs_are_refused(self) -> None:
        for args in ((-1, ["run-a"]), (1.5, ["run-a"]), (10, []), (10, ["run-a", "run-a"])):
            with self.subTest(args=args):
                with self.assertRaises(ContractError):
                    allocate_infrastructure(*args)
        with self.assertRaises(ContractError):
            InfrastructureCost(10, "hourly")

    def test_summary_shows_infrastructure_apart_from_model_and_tool_cost(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate", "refund-over-budget")]
        summary = summarize(runs, infrastructure=InfrastructureCost(9000))
        assert summary.infrastructure is not None
        self.assertEqual(summary.infrastructure.amount_microusd, 9000)
        self.assertEqual(summary.infrastructure.rule, InfrastructureRule.EQUAL_PER_RUN)
        self.assertEqual(
            summary.infrastructure.shares,
            (
                ("run-refund-duplicate", 3000),
                ("run-refund-over-budget", 3000),
                ("run-refund-recovered", 3000),
            ),
        )
        self.assertEqual(summary.total_microusd, 102500)
        self.assertEqual(summary.cost_per_success_microusd, 51250)
        with self.assertRaises(ContractError):
            summarize([], infrastructure=InfrastructureCost(9000))


class BudgetTest(unittest.TestCase):
    def test_state_boundaries_without_floats(self) -> None:
        cases = [
            ((0, 100), BudgetState.UNDER),
            ((79, 100), BudgetState.UNDER),
            ((80, 100), BudgetState.NEAR),
            ((100, 100), BudgetState.NEAR),
            ((101, 100), BudgetState.OVER),
            ((0, 0), BudgetState.UNDER),
            ((1, 0), BudgetState.OVER),
            ((None, 100), BudgetState.UNKNOWN),
            ((50, None), BudgetState.UNKNOWN),
        ]
        for (spend, limit), expected in cases:
            with self.subTest(spend=spend, limit=limit):
                self.assertEqual(budget_state(spend, limit), expected)
        self.assertEqual(budget_state(100, 100, lower_bound=True), BudgetState.UNKNOWN)
        self.assertEqual(budget_state(101, 100, lower_bound=True), BudgetState.OVER)
        for args in ((-1, 100), (1.5, 100), (10, -1), (True, 100)):
            with self.subTest(args=args):
                with self.assertRaises(ContractError):
                    budget_state(*args)

    def test_run_and_window_states_for_a_window(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate", "refund-over-budget")]
        report = evaluate_budgets(summarize(runs), per_run_limit_microusd=50000, window_limit_microusd=110000)
        self.assertEqual(
            report.per_run_states,
            (
                ("run-refund-duplicate", BudgetState.UNDER),
                ("run-refund-over-budget", BudgetState.OVER),
                ("run-refund-recovered", BudgetState.UNDER),
            ),
        )
        self.assertEqual(report.per_run, BudgetState.OVER)
        self.assertEqual(report.window, BudgetState.NEAR)
        unknown = evaluate_budgets(summarize(runs))
        self.assertEqual(unknown.per_run, BudgetState.UNKNOWN)
        self.assertEqual(unknown.window, BudgetState.UNKNOWN)

    def test_unknown_cost_is_unknown_unless_the_lower_bound_is_already_over(self) -> None:
        data = run_dict()
        data["usage"] = None
        mixed = summarize([load_sample("refund-recovered"), Run.from_dict(data)])
        self.assertTrue(mixed.total_is_lower_bound)
        report = evaluate_budgets(mixed, per_run_limit_microusd=50000, window_limit_microusd=50000)
        self.assertEqual(report.per_run_states, (
            ("run-clean", BudgetState.UNKNOWN),
            ("run-refund-recovered", BudgetState.UNDER),
        ))
        self.assertEqual(report.per_run, BudgetState.UNKNOWN)
        self.assertEqual(report.window, BudgetState.UNKNOWN)
        over = evaluate_budgets(mixed, window_limit_microusd=10000)
        self.assertEqual(over.window, BudgetState.OVER)

    def test_empty_window_has_no_spend(self) -> None:
        empty = summarize([])
        report = evaluate_budgets(empty, per_run_limit_microusd=100, window_limit_microusd=100)
        self.assertEqual(report.per_run, BudgetState.UNDER)
        self.assertEqual(report.window, BudgetState.UNDER)
        self.assertEqual(report.per_run_states, ())


class ExportTest(unittest.TestCase):
    def test_json_export_has_schema_version_summary_runs_and_infrastructure(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate", "refund-over-budget")]
        summary = summarize(
            runs,
            infrastructure=InfrastructureCost(9000),
            price_table_sha256="b" * 64,
        )
        exported = export_json(summary)
        data = json.loads(exported)
        self.assertEqual(data["schema_version"], EXPORT_SCHEMA_VERSION)
        self.assertEqual(data["attempts"], 3)
        self.assertEqual(data["successes"], 2)
        self.assertEqual(data["useful_microusd"], 89500)
        self.assertEqual(data["retry_microusd"], 6500)
        self.assertEqual(data["duplicate_microusd"], 6500)
        self.assertEqual(data["fallback_microusd"], 0)
        self.assertEqual(data["total_microusd"], 102500)
        self.assertEqual(data["cost_per_success_microusd"], 51250)
        self.assertFalse(data["total_is_lower_bound"])
        self.assertEqual(data["price_table_sha256"], "b" * 64)
        self.assertEqual(data["infrastructure"]["amount_microusd"], 9000)
        self.assertEqual(data["infrastructure"]["rule"], "equal_per_run")
        self.assertEqual(set(data["infrastructure"]["shares"].values()), {3000})
        self.assertEqual([row["run_id"] for row in data["runs"]], data["run_ids"])
        for row in data["runs"]:
            self.assertTrue(row["cost_known"])
            self.assertTrue(row["outcome_known"])
            self.assertEqual(row["infrastructure_microusd"], 3000)
        self.assertEqual(export_json(summarize(list(reversed(runs)), infrastructure=InfrastructureCost(9000), price_table_sha256="b" * 64)), exported)

    def test_csv_export_has_stable_columns_and_schema_version(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate", "refund-over-budget")]
        summary = summarize(runs, infrastructure=InfrastructureCost(9000))
        rows = list(csv.reader(io.StringIO(export_csv(summary))))
        self.assertEqual(tuple(rows[0]), CSV_COLUMNS)
        row = dict(zip(rows[0], rows[1], strict=True))
        self.assertEqual(row["schema_version"], EXPORT_SCHEMA_VERSION)
        self.assertEqual(row["attempts"], "3")
        self.assertEqual(row["successes"], "2")
        self.assertEqual(row["total_microusd"], "102500")
        self.assertEqual(row["cost_per_success_microusd"], "51250")
        self.assertEqual(row["limit_microusd"], "50000")
        self.assertEqual(row["infrastructure_microusd"], "9000")
        self.assertEqual(row["infrastructure_rule"], "equal_per_run")
        self.assertEqual(row["total_is_lower_bound"], "false")
        self.assertEqual(
            json.loads(row["run_ids"]),
            sorted(r["run_id"] for r in summary.to_dict()["runs"]),
        )
        self.assertEqual(json.loads(row["unknown_run_ids"]), [])
        self.assertEqual(json.loads(row["unknown_cost_run_ids"]), [])

    def test_unknown_runs_and_total_are_marked_in_both_exports(self) -> None:
        data = run_dict()
        data["usage"] = None
        summary = summarize(Run.from_dict(data))
        exported = json.loads(export_json(summary))
        self.assertIsNone(exported["total_microusd"])
        self.assertIsNone(exported["useful_microusd"])
        self.assertFalse(exported["total_is_lower_bound"])
        self.assertEqual(exported["unknown_runs"], 1)
        self.assertEqual(exported["unknown_cost_runs"], 1)
        self.assertEqual(exported["unknown_run_ids"], ["run-clean"])
        self.assertIsNone(exported["runs"][0]["total_microusd"])
        row = dict(zip(*list(csv.reader(io.StringIO(export_csv(summary)))), strict=True))
        self.assertEqual(row["total_is_lower_bound"], "false")
        self.assertEqual(row["total_microusd"], "")
        self.assertEqual(row["useful_microusd"], "")
        self.assertEqual(json.loads(row["unknown_cost_run_ids"]), ["run-clean"])
        self.assertEqual(row["cost_per_success_microusd"], "")

    def test_csv_cells_are_safe_and_negative_numbers_stay_numbers(self) -> None:
        for text in ("=SUM(A1)", "+cmd", "-cmd", "@cmd", "\tcmd", "-1+2"):
            with self.subTest(text=text):
                self.assertEqual(safe_csv_cell(text), "'" + text)
        self.assertEqual(safe_csv_cell("-1500"), "-1500")
        self.assertEqual(safe_csv_cell(-1500), "-1500")
        self.assertEqual(safe_csv_cell(0), "0")
        self.assertEqual(safe_csv_cell(True), "true")
        self.assertEqual(safe_csv_cell(None), "")
        with self.assertRaises(ContractError):
            safe_csv_cell(1.5)
        evil = EconomicsSummary(
            runs=(RunCost("=cmd", 1, 10, 0, 0, 0, 10, 10, None),),
            attempts=1,
            successes=1,
            useful_microusd=10,
            retry_microusd=0,
            duplicate_microusd=0,
            fallback_microusd=0,
            total_microusd=10,
            cost_per_success_microusd=10,
            unknown_run_ids=(),
        )
        rows = list(csv.reader(io.StringIO(export_csv(evil))))
        row = dict(zip(rows[0], rows[1], strict=True))
        self.assertTrue(row["run_ids"].startswith("["))
        self.assertEqual(json.loads(row["run_ids"]), ["=cmd"])
        self.assertEqual(row["total_microusd"], "10")
        tricky = EconomicsSummary(
            runs=(
                RunCost('run-"q"', 1, 5, 0, 0, 0, 5, 5, None),
                RunCost('run-1;2', 1, 10, 0, 0, 0, 10, 10, None),
            ),
            attempts=2,
            successes=2,
            useful_microusd=15,
            retry_microusd=0,
            duplicate_microusd=0,
            fallback_microusd=0,
            total_microusd=15,
            cost_per_success_microusd=8,
            unknown_run_ids=(),
        )
        tricky_rows = list(csv.reader(io.StringIO(export_csv(tricky))))
        tricky_row = dict(zip(tricky_rows[0], tricky_rows[1], strict=True))
        self.assertEqual(json.loads(tricky_row["run_ids"]), ['run-"q"', 'run-1;2'])


class ReconciliationTest(unittest.TestCase):
    WINDOW = ("refund-recovered", "refund-duplicate", "refund-over-budget")

    def window(self) -> EconomicsSummary:
        return summarize([load_sample(name) for name in self.WINDOW])

    def test_four_groups_always_add_to_total(self) -> None:
        summaries = [summarize(load_sample(name)) for name in SAMPLES] + [
            self.window(),
            summarize([]),
        ]
        for summary in summaries:
            with self.subTest(runs=summary.attempts):
                if summary.total_microusd is None:
                    self.assertIsNone(summary.useful_microusd)
                    self.assertIsNone(summary.retry_microusd)
                    self.assertIsNone(summary.duplicate_microusd)
                    self.assertIsNone(summary.fallback_microusd)
                else:
                    self.assertEqual(
                        summary.useful_microusd
                        + summary.retry_microusd
                        + summary.duplicate_microusd
                        + summary.fallback_microusd,
                        summary.total_microusd,
                    )
                for item in summary.runs:
                    if item.total_microusd is not None:
                        self.assertEqual(
                            item.useful_microusd
                            + item.retry_microusd
                            + item.duplicate_microusd
                            + item.fallback_microusd,
                            item.total_microusd,
                        )

    def test_run_totals_add_to_the_window_total(self) -> None:
        runs = [load_sample(name) for name in SAMPLES]
        summary = summarize(runs)
        self.assertEqual(summary.total_microusd, sum(item.total_microusd for item in summary.runs if item.total_microusd is not None))
        self.assertEqual(summary.total_microusd, 115000)
        self.assertEqual(summary.useful_microusd, 102000)
        self.assertEqual(summary.retry_microusd, 6500)
        self.assertEqual(summary.duplicate_microusd, 6500)
        self.assertEqual(summary.fallback_microusd, 0)
        self.assertEqual(summary.attempts, 4)
        self.assertEqual(summary.successes, 2)
        self.assertEqual(summary.unknown_run_ids, ("run-refund-missing-evidence",))
        self.assertTrue(summary.cost_per_success_microusd is None)

    def test_reordering_events_and_runs_changes_nothing(self) -> None:
        events = events_of(
            tool_call("call-1", model_call_id="m1"),
            tool_result("call-1"),
            ModelUsage("u1", "synthetic-model-small", 10, 5, chose=("m1",)),
        )
        expected = usage_from_events(events, table_at_start())
        self.assertEqual(usage_from_events(list(reversed(events)), table_at_start()), expected)
        runs = [load_sample(name) for name in self.WINDOW]
        self.assertEqual(summarize(runs), summarize(list(reversed(runs))))
        data = run_dict()
        data["usage"] = list(reversed(data["usage"]))
        summary = summarize(Run.from_dict(data))
        self.assertEqual(summary.total_microusd, 15000)
        self.assertEqual(summary.useful_microusd, 15000)
        self.assertEqual(summary.cost_per_success_microusd, 15000)

    def test_whole_numbers_of_microusd_everywhere_without_floating_point(self) -> None:
        summary = self.window()
        exported = json.loads(export_json(summary))

        def walk(value: object) -> None:
            if isinstance(value, dict):
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)
            elif not isinstance(value, bool):
                self.assertNotIsInstance(value, float)
                if isinstance(value, int):
                    self.assertIs(type(value), int)

        walk(exported)
        money = (
            summary.total_microusd,
            summary.useful_microusd,
            summary.retry_microusd,
            summary.duplicate_microusd,
            summary.fallback_microusd,
        )
        self.assertTrue(all(type(value) is int for value in money))
        for bad in (1.5, "5"):
            with self.assertRaises(ContractError):
                RunCost("run-x", 1, bad, 0, 0, 0, bad, bad, None)
        with self.assertRaises(ContractError):
            budget_state(1.5, 100)
        with self.assertRaises(ContractError):
            allocate_infrastructure(1.5, ["run-x"])
        with self.assertRaises(ContractError):
            safe_csv_cell(1.5)

    def test_missing_usage_gives_unknown_cost_never_a_plain_number(self) -> None:
        for usage in (None, []):
            with self.subTest(usage=usage):
                data = run_dict()
                data["usage"] = usage
                summary = summarize(Run.from_dict(data))
                self.assertIsNone(summary.runs[0].total_microusd)
                self.assertIsNone(summary.total_microusd)
                self.assertIsNone(summary.useful_microusd)
                self.assertFalse(summary.total_is_lower_bound)
                self.assertEqual(summary.unknown_cost_run_ids, ("run-clean",))
                self.assertEqual(summary.unknown_cost_runs, 1)
                self.assertIsNone(summary.cost_per_success_microusd)
                exported = json.loads(export_json(summary))
                self.assertIsNone(exported["total_microusd"])
                self.assertFalse(exported["total_is_lower_bound"])
                self.assertEqual(exported["unknown_cost_runs"], 1)

    def test_unknown_price_gives_unknown_cost_never_zero(self) -> None:
        table = load_synthetic_prices().tables[0]
        self.assertIsNone(table.cost_of(ModelUsage("u", "unknown-model", 100, 100)))
        events = events_of(
            tool_call("call-1"),
            model_usage("u1", "unknown-model", input_tokens=100, output_tokens=100),
        )
        self.assertIsNone(usage_from_events(events, table))
        data = run_dict()
        data["usage"] = None
        summary = summarize(Run.from_dict(data))
        self.assertIsNone(summary.runs[0].total_microusd)
        self.assertIsNone(summary.total_microusd)
        self.assertFalse(summary.total_is_lower_bound)
        self.assertIsNone(summary.cost_per_success_microusd)

    def test_no_success_gives_no_cost_per_success(self) -> None:
        summary = summarize(load_sample("refund-duplicate"))
        self.assertEqual(summary.successes, 0)
        self.assertIsNone(summary.cost_per_success_microusd)
        self.assertEqual(summary.attempts, 1)
        self.assertEqual(summary.total_microusd, 19000)

    def test_duplicate_refund_cost_is_in_the_duplicate_group(self) -> None:
        summary = summarize(load_sample("refund-duplicate"))
        self.assertEqual(summary.duplicate_microusd, 6500)
        self.assertEqual(summary.retry_microusd, 0)
        self.assertEqual(summary.useful_microusd, 12500)
        self.assertEqual(summary.fallback_microusd, 0)
        self.assertEqual(summary.successes, 0)

    def test_fallback_model_cost_is_in_the_fallback_group(self) -> None:
        summary = summarize(Run.from_dict(fallback_data()))
        self.assertEqual(summary.fallback_microusd, 1500)
        self.assertEqual(summary.useful_microusd, 2500)
        self.assertEqual(summary.retry_microusd, 0)
        self.assertEqual(summary.duplicate_microusd, 0)
        self.assertEqual(summary.total_microusd, 4000)
        self.assertEqual(summary.cost_per_success_microusd, 4000)

    def test_bad_total_and_good_example_give_clear_oracles(self) -> None:
        with self.assertRaises(ContractError):
            EconomicsSummary(
                runs=(RunCost("run-x", 1, 10, 0, 0, 0, 10, 10, None),),
                attempts=1,
                successes=1,
                useful_microusd=10,
                retry_microusd=0,
                duplicate_microusd=0,
                fallback_microusd=0,
                total_microusd=99,
                cost_per_success_microusd=99,
                unknown_run_ids=(),
            )
        good = self.window()
        self.assertEqual(good.total_microusd, 102500)
        self.assertEqual(good.cost_per_success_microusd, 51250)


class DocsWorkedExampleTest(unittest.TestCase):
    def test_docs_numbers_match_the_worked_example(self) -> None:
        runs = [load_sample(name) for name in ("refund-recovered", "refund-duplicate", "refund-over-budget")]
        summary = summarize(runs, infrastructure=InfrastructureCost(9000))
        self.assertEqual(summary.total_microusd, 102500)
        self.assertEqual(summary.useful_microusd, 89500)
        self.assertEqual(summary.retry_microusd, 6500)
        self.assertEqual(summary.duplicate_microusd, 6500)
        self.assertEqual(summary.fallback_microusd, 0)
        self.assertEqual(summary.attempts, 3)
        self.assertEqual(summary.successes, 2)
        self.assertEqual(summary.cost_per_success_microusd, 51250)
        assert summary.infrastructure is not None
        self.assertEqual(dict(summary.infrastructure.shares), {
            "run-refund-duplicate": 3000,
            "run-refund-over-budget": 3000,
            "run-refund-recovered": 3000,
        })
        budgets = evaluate_budgets(summary, per_run_limit_microusd=50000, window_limit_microusd=110000)
        self.assertEqual(budgets.per_run, BudgetState.OVER)
        self.assertEqual(budgets.window, BudgetState.NEAR)
        table = load_synthetic_prices().tables[0]
        self.assertEqual(
            table.cost_of(ModelUsage("u", "synthetic-model-small", 1000, 200, cached_input_tokens=400)),
            1040,
        )
        text = (Path(__file__).parent.parent / "docs" / "economics.md").read_text(encoding="utf-8")
        for expected in (
            "102500",
            "89500",
            "51250",
            "6500",
            "3000",
            "1040",
            "19000",
            "64500",
            "12500",
            "50000",
            "110000",
            "9000",
            "80%",
            "attempts",
            "floating point",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)


if __name__ == "__main__":
    unittest.main()
