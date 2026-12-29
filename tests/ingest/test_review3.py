from __future__ import annotations

import json
import unittest
from dataclasses import replace

from plotarmor.contract import Status
from plotarmor.engine import check_run
from plotarmor.ingest import read
from plotarmor.ingest.model import Collector, _Draft, _ordered_drafts
from plotarmor.ingest.types import Place, Ref
from plotarmor.runtime import to_run
from plotarmor.schema import (
    Delegation,
    EffectsRead,
    Event,
    Payload,
    ReadBack,
    RunEnded,
    RunOutcome,
    RunStarted,
    SideEffectKind,
    ToolCall,
    ToolDef,
    ToolResult,
)
from tests.ingest.support import context
from tests.ingest.test_damage import attr, log_line, otel, span, tool_span


def _array_mapping() -> dict[str, str]:
    return {
        name: name
        for name in (
            "kind",
            "timestamp",
            "call_id",
            "tool",
            "arguments",
            "result",
            "status",
            "duration_ms",
            "requests",
            "tools",
            "effects",
        )
    }


def _array_source(*, reading_before_call: bool, second_call: bool = False) -> str:
    request = {
        "kind": "requests",
        "timestamp": 100,
        "requests": [
            {
                "id": "request-1",
                "source": "test",
                "tool": "refund",
                "fields": {"order": "o1", "amount": 10},
                "count": 1,
            }
        ],
    }
    def call(call_id: str) -> dict:
        return {
            "kind": "tool_call",
            "timestamp": 100,
            "call_id": call_id,
            "tool": "refund",
            "arguments": {"order": "o1", "amount": 10},
        }

    def result(call_id: str, effect_id: str) -> dict:
        return {
            "kind": "tool_result",
            "timestamp": 100,
            "call_id": call_id,
            "status": "ok",
            "result": {"refund_id": effect_id, "order": "o1", "amount": 10},
            "duration_ms": 0,
        }
    reading = {
        "kind": "effects_read",
        "timestamp": 100,
        "tools": ["refund"],
        "effects": [
            {
                "id": "refund-1",
                "tool": "refund",
                "call_id": "call-1",
                "fields": {"order": "o1", "amount": 10},
            }
        ],
    }
    records: list[dict | None] = [request, {"kind": "message", "timestamp": 100, "message": "filler-1"}]
    if reading_before_call:
        records.extend([reading, *({"kind": "message", "timestamp": 100, "message": f"filler-{i}"} for i in range(3, 10)), call("call-1"), result("call-1", "refund-1")])
    else:
        records.extend([call("call-1"), result("call-1", "refund-1"), *({"kind": "message", "timestamp": 100, "message": f"filler-{i}"} for i in range(4, 10)), reading])
        if second_call:
            records.extend([call("call-2"), result("call-2", "refund-2")])
    return json.dumps(records, separators=(",", ":"))


def _assess_imported(source: str):
    imported = read(source, context("array.json", _array_mapping()))
    tool = ToolDef(
        "refund",
        "1",
        {
            "type": "object",
            "properties": {"order": {"type": "string"}, "amount": {"type": "integer"}},
            "required": ["order", "amount"],
        },
        SideEffectKind.WRITE,
        timeout_ms=1000,
        identity_fields=("order", "amount"),
        read_back=ReadBack(0),
    )
    events = [
        replace(event, body=replace(event.body, tools=(tool,)))
        if isinstance(event.body, RunStarted)
        else event
        for event in imported.events
    ]
    events.append(
        Event(
            "org-demo",
            "project-demo",
            "run-1",
            len(events) + 1,
            100,
            RunEnded(RunOutcome.COMPLETED),
            source_ref=events[-1].source_ref,
        )
    )
    return imported, check_run(to_run(events))


def codes(result) -> list[str]:
    return [problem.code for problem in result.problems]


class Review3Test(unittest.TestCase):
    def test_equal_time_reading_uses_source_order_before_a_later_write(self) -> None:
        source = "\n".join(
            [
                log_line(
                    ts=100,
                    kind="requests",
                    requests=[
                        {
                            "id": "request-1",
                            "source": "test",
                            "tool": "refund",
                            "fields": {"order": "o1", "amount": 10},
                            "count": 1,
                        }
                    ],
                ),
                log_line(
                    ts=100,
                    kind="tool_call",
                    call_id="call-1",
                    tool="refund",
                    arguments={"order": "o1", "amount": 10},
                    idempotency_key="key-1",
                ),
                log_line(
                    ts=100,
                    kind="tool_result",
                    call_id="call-1",
                    status="ok",
                    result={"refund_id": "refund-1", "order": "o1", "amount": 10},
                    duration_ms=0,
                ),
                log_line(
                    ts=100,
                    kind="effects_read",
                    tools=["refund"],
                    effects=[
                        {
                            "id": "refund-1",
                            "tool": "refund",
                            "call_id": "call-1",
                            "idempotency_key": "key-1",
                            "fields": {"order": "o1", "amount": 10},
                        }
                    ],
                ),
                log_line(
                    ts=100,
                    kind="tool_call",
                    call_id="call-2",
                    tool="refund",
                    arguments={"order": "o1", "amount": 10},
                    idempotency_key="key-2",
                ),
                log_line(
                    ts=100,
                    kind="tool_result",
                    call_id="call-2",
                    status="ok",
                    result={"refund_id": "refund-2", "order": "o1", "amount": 10},
                    duration_ms=0,
                ),
            ]
        )
        imported = read(source, context("same-time-double-write.jsonl"))
        self.assertEqual(
            [event.body.kind for event in imported.events[1:]],
            [
                "tool_call",
                "tool_result",
                "effects_read",
                "tool_call",
                "tool_result",
            ],
        )

        tool = ToolDef(
            "refund",
            "1",
            {
                "type": "object",
                "properties": {"order": {"type": "string"}, "amount": {"type": "integer"}},
                "required": ["order", "amount"],
            },
            SideEffectKind.WRITE,
            timeout_ms=1000,
            identity_fields=("order", "amount"),
            read_back=ReadBack(0),
        )
        events = [
            replace(event, body=replace(event.body, tools=(tool,)))
            if isinstance(event.body, RunStarted)
            else event
            for event in imported.events
        ]
        events.append(
            Event(
                "org-demo",
                "project-demo",
                "run-1",
                len(events) + 1,
                100,
                RunEnded(RunOutcome.COMPLETED),
                source_ref=events[-1].source_ref,
            )
        )
        result = check_run(to_run(events))
        statuses = {finding.check: finding.status for finding in result.findings}
        self.assertIs(statuses["outcome.requested_effects"], Status.NOT_ASSESSED)
        self.assertIs(statuses["idempotency.no_duplicate_actions"], Status.NOT_ASSESSED)

    def test_equal_time_array_order_uses_numeric_indexes(self) -> None:
        honest, honest_result = _assess_imported(_array_source(reading_before_call=False))
        self.assertEqual(
            [event.body.kind for event in honest.events[1:]],
            ["tool_call", "tool_result", "effects_read"],
        )
        honest_statuses = {finding.check: finding.status for finding in honest_result.findings}
        self.assertIs(honest_statuses["outcome.requested_effects"], Status.MET)

        before, before_result = _assess_imported(_array_source(reading_before_call=True))
        self.assertLess(
            next(event.seq for event in before.events if isinstance(event.body, EffectsRead)),
            next(event.seq for event in before.events if isinstance(event.body, ToolCall)),
        )
        before_statuses = {finding.check: finding.status for finding in before_result.findings}
        self.assertIs(before_statuses["outcome.requested_effects"], Status.NOT_ASSESSED)

        double, double_result = _assess_imported(
            _array_source(reading_before_call=False, second_call=True)
        )
        double_statuses = {finding.check: finding.status for finding in double_result.findings}
        self.assertIs(double_statuses["outcome.requested_effects"], Status.NOT_ASSESSED)

    def test_conflicting_delegations_with_one_child_run_id(self) -> None:
        root = span(
            "root",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "support"),
            ],
        )
        first = span(
            "child-a",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "helper-a"),
                attr("plotarmor.child_run_id", "child-1"),
            ],
            parent="root",
        )
        second = span(
            "child-b",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "helper-b"),
                attr("plotarmor.child_run_id", "child-1"),
            ],
            parent="root",
        )
        result = read(otel([root, first, second]), context("delegation.json"))
        delegations = [event.body for event in result.events if isinstance(event.body, Delegation)]
        self.assertEqual(len(delegations), 1)
        self.assertIn("conflicting_delegation", codes(result))
        reverse = read(otel([root, second, first]), context("delegation.json"))
        reverse_delegations = [
            event.body for event in reverse.events if isinstance(event.body, Delegation)
        ]
        self.assertEqual(
            [item.to_dict() for item in delegations],
            [item.to_dict() for item in reverse_delegations],
        )

        equal_second = span(
            "child-c",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "helper-a"),
                attr("plotarmor.child_run_id", "child-1"),
            ],
            parent="root",
        )
        equal = read(otel([root, first, equal_second]), context("delegation-equal.json"))
        equal_delegations = [
            event.body for event in equal.events if isinstance(event.body, Delegation)
        ]
        self.assertEqual(len(equal_delegations), 1)
        self.assertFalse(any(code == "conflicting_delegation" for code in codes(equal)))

    def test_missing_source_position_puts_reading_before_calls(self) -> None:
        reading_ref = Ref("source-a", Place(None, None, "$[2]"), "a" * 64)
        call_ref = Ref("source-a", Place(None, None, "$[10]"), "b" * 64)
        reading = _Draft(100, 100, 70, "reading", reading_ref, EffectsRead(("refund",), ()))
        call = _Draft(100, 100, 30, "call", call_ref, ToolCall("call-1", "refund", "1", Payload.of({})))
        ordered = _ordered_drafts([call, reading], Collector("source-a", reading_ref))
        self.assertIsInstance(ordered[0].body, EffectsRead)

    def test_different_sources_put_reading_before_calls(self) -> None:
        reading_ref = Ref("source-b", Place(2, 1, "line[2]"), "a" * 64)
        call_ref = Ref("source-a", Place(1, 1, "line[1]"), "b" * 64)
        reading = _Draft(100, 100, 70, "reading", reading_ref, EffectsRead(("refund",), ()))
        call = _Draft(100, 100, 30, "call", call_ref, ToolCall("call-1", "refund", "1", Payload.of({})))
        ordered = _ordered_drafts([call, reading], Collector("source-a", reading_ref))
        self.assertIsInstance(ordered[0].body, EffectsRead)

    def test_conflicting_effects_with_one_id_in_one_record(self) -> None:
        first = {"id": "e1", "tool": "refund", "fields": {"order": "a"}}
        second = {"id": "e1", "tool": "refund", "fields": {"order": "b"}}
        source = log_line(ts=0, kind="effects_read", tools=["refund"], effects=[first, second])
        result = read(source, context("effects.jsonl"))
        events = [event.body for event in result.events if isinstance(event.body, EffectsRead)]
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0].effects), 1)
        self.assertIn("conflicting_effect", codes(result))
        reverse = read(
            log_line(ts=0, kind="effects_read", tools=["refund"], effects=[second, first]),
            context("effects.jsonl"),
        )
        reverse_events = [
            event.body for event in reverse.events if isinstance(event.body, EffectsRead)
        ]
        self.assertEqual(
            [item.to_dict() for item in events],
            [item.to_dict() for item in reverse_events],
        )

        equal_source = log_line(
            ts=0, kind="effects_read", tools=["refund"], effects=[first, dict(first)]
        )
        equal = read(equal_source, context("effects-equal.jsonl"))
        equal_events = [event.body for event in equal.events if isinstance(event.body, EffectsRead)]
        self.assertEqual(len(equal_events), 1)
        self.assertEqual(len(equal_events[0].effects), 1)
        self.assertFalse(any(code == "conflicting_effect" for code in codes(equal)))

    def test_conflicting_calls_and_retry_fields_keep_one_and_conflict(self) -> None:
        first = log_line(
            ts=0,
            kind="tool_call",
            call_id="dup-1",
            tool="refund",
            arguments={"order": "a"},
        )
        second = log_line(
            ts=0,
            kind="tool_call",
            call_id="dup-1",
            tool="refund",
            arguments={"order": "b"},
        )
        result = read(first + "\n" + second, context("calls.jsonl"))
        calls = [event.body for event in result.events if isinstance(event.body, ToolCall)]
        self.assertEqual(len(calls), 1)
        self.assertIn("conflicting_call", codes(result))
        reverse = read(second + "\n" + first, context("calls.jsonl"))
        reverse_calls = [event.body for event in reverse.events if isinstance(event.body, ToolCall)]
        self.assertEqual(
            [call.to_dict() for call in calls],
            [call.to_dict() for call in reverse_calls],
        )

        retry_one = log_line(
            ts=0,
            kind="tool_call",
            call_id="retry-1",
            tool="refund",
            arguments={"order": "a"},
            retry_of="c0",
        )
        retry_two = log_line(
            ts=0,
            kind="tool_call",
            call_id="retry-1",
            tool="refund",
            arguments={"order": "a"},
            retry_of="c1",
        )
        retry_result = read(retry_one + "\n" + retry_two, context("retries.jsonl"))
        retry_calls = [
            event.body for event in retry_result.events if isinstance(event.body, ToolCall)
        ]
        self.assertEqual(len(retry_calls), 1)
        self.assertIn("conflicting_call", codes(retry_result))

        equal = read(first + "\n" + first, context("calls-equal.jsonl"))
        equal_calls = [event.body for event in equal.events if isinstance(event.body, ToolCall)]
        self.assertEqual(len(equal_calls), 1)
        self.assertFalse(any(code == "conflicting_call" for code in codes(equal)))

    def test_conflicting_requests_and_results_keep_one_and_conflict(self) -> None:
        requests = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="requests",
                    requests=[
                        {
                            "id": "req-1",
                            "source": "support",
                            "tool": "refund",
                            "fields": {"order": "a"},
                            "count": 1,
                        }
                    ],
                ),
                log_line(
                    ts=0,
                    kind="requests",
                    requests=[
                        {
                            "id": "req-1",
                            "source": "support",
                            "tool": "refund",
                            "fields": {"order": "b"},
                            "count": 1,
                        }
                    ],
                ),
            ]
        )
        request_result = read(requests, context("requests.jsonl"))
        run = request_result.events[0].body
        self.assertEqual([item.id for item in run.context.requests], ["req-1"])
        self.assertIn("conflicting_request", codes(request_result))
        equal_requests = requests.splitlines()[0]
        equal_result = read(equal_requests + "\n" + equal_requests, context("requests-equal.jsonl"))
        run = equal_result.events[0].body
        self.assertEqual([item.id for item in run.context.requests], ["req-1"])
        self.assertFalse(any(code == "conflicting_request" for code in codes(equal_result)))

        results = "\n".join(
            [
                log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    result={"ok": True, "note": "a"},
                    duration_ms=10,
                ),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    result={"ok": True, "note": "b"},
                    duration_ms=10,
                ),
            ]
        )
        result = read(results, context("results.jsonl"))
        tool_results = [event.body for event in result.events if isinstance(event.body, ToolResult)]
        self.assertEqual(len(tool_results), 1)
        self.assertIn("conflicting_results", codes(result))
        equal_result = results.splitlines()
        equal_results_source = "\n".join(
            [equal_result[0], equal_result[1], equal_result[1]]
        )
        equal = read(equal_results_source, context("results-equal.jsonl"))
        equal_results = [event.body for event in equal.events if isinstance(event.body, ToolResult)]
        self.assertEqual(len(equal_results), 1)
        self.assertFalse(any(code == "conflicting_results" for code in codes(equal)))

    def test_span_without_trace_id_beside_named_trace_reports_problem(self) -> None:
        named = tool_span("s1", call_id="c1")
        named["traceId"] = "trace-a"
        missing = tool_span("s2", call_id="c2")
        del missing["traceId"]
        result = read(otel([named, missing]), context("mixed-trace.json"))
        self.assertIn("missing_trace_id", codes(result))
        calls = [event.body.call_id for event in result.events if isinstance(event.body, ToolCall)]
        self.assertEqual(calls, ["c1"])


if __name__ == "__main__":
    unittest.main()
