from __future__ import annotations

import hashlib
import json
import unittest

from plotarmor.contract import Status, Verdict
from plotarmor.engine import check_run
from plotarmor.ingest import read
from plotarmor.runtime import to_run
from plotarmor.schema import (
    Message,
    PayloadState,
    SourceRef,
    ToolCall,
    ToolResult,
)
from tests.ingest.support import context, fixture_bytes, read_fixture
from tests.ingest.test_damage import attr, log_line, otel, tool_span


def kinds(result) -> list[str]:
    return [event.body.kind for event in result.events]


def codes(result) -> list[str]:
    return [problem.code for problem in result.problems]


def find_event(result, body_type):
    return next(event for event in result.events if isinstance(event.body, body_type))


class ReviewFixTest(unittest.TestCase):
    def test_missing_and_invalid_timestamps_store_null_with_source_ref(self) -> None:
        missing = log_line(kind="tool_call", call_id="c1", tool="refund", arguments={})
        result = read(missing, context("missing.jsonl"))
        call = find_event(result, ToolCall)
        self.assertIsNone(call.at_ms)
        self.assertIsInstance(call.source_ref, SourceRef)
        self.assertEqual(call.source_ref.source, "missing.jsonl")
        self.assertEqual(call.source_ref.sha256, hashlib.sha256(missing.encode()).hexdigest())
        self.assertIn("line 1", call.source_ref.position)
        self.assertIn("missing_timestamp", codes(result))

        invalid = log_line(ts="not-a-time", kind="tool_call", call_id="c2", tool="refund", arguments={})
        result = read(invalid, context("invalid.jsonl"))
        call = find_event(result, ToolCall)
        self.assertIsNone(call.at_ms)
        self.assertIsInstance(call.source_ref, SourceRef)
        self.assertEqual(call.source_ref.sha256, hashlib.sha256(invalid.encode()).hexdigest())
        self.assertIn("invalid_timestamp", codes(result))

        # The span helper sets a start time; remove it to check the OTel path too.
        document = json.loads(otel([tool_span("s1")]))
        del document["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["startTimeUnixNano"]
        otel_result = read(json.dumps(document), context("untimed.json"))
        call = find_event(otel_result, ToolCall)
        self.assertIsNone(call.at_ms)
        self.assertIsInstance(call.source_ref, SourceRef)
        self.assertIn("missing_timestamp", codes(otel_result))

    def test_missing_duration_stores_null(self) -> None:
        source = "\n".join(
            [
                log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                log_line(ts=10, kind="tool_result", call_id="c1", status="ok", result={"ok": True}),
            ]
        )
        result = read(source, context("duration.jsonl"))
        tool_result = find_event(result, ToolResult).body
        self.assertIsNone(tool_result.duration_ms)
        event = find_event(result, ToolResult)
        self.assertIsInstance(event.source_ref, SourceRef)
        self.assertIn("missing_duration", codes(result))

    def test_open_otel_span_with_result_has_no_tool_result(self) -> None:
        source = otel([tool_span("s1", end=None, result='{"ok":true}')])
        result = read(source, context("open.json"))
        self.assertIn("tool_call", kinds(result))
        self.assertNotIn("tool_result", kinds(result))
        self.assertIn("partial_span", codes(result))
        self.assertIn("call_without_result", codes(result))

    def test_literal_path_key_cannot_replace_the_span_source_reference(self) -> None:
        item = tool_span("s1")
        path = "resourceSpans[0].scopeSpans[0].spans[0]"
        document = json.loads(otel([item]))
        document[path] = {"unrelated": True}
        source = json.dumps(document)
        result = read(source, context("span.json"))
        raw = json.dumps(item)
        expected = hashlib.sha256(raw.encode()).hexdigest()
        for body_type in (ToolCall, ToolResult):
            ref = find_event(result, body_type).source_ref
            self.assertEqual(ref.sha256, expected)
            self.assertEqual(ref.position, f"$.{path}, line 1, column {source.index(raw) + 1}")

    def test_events_carry_contract_source_ref_and_no_side_table(self) -> None:
        result = read_fixture("logs_good.jsonl")
        self.assertFalse(hasattr(result, "refs"))
        lines = fixture_bytes("logs_good.jsonl").decode().splitlines()
        self.assertEqual(result.events[0].source_ref.position, "line 1")
        self.assertEqual(
            result.events[0].source_ref.sha256,
            hashlib.sha256(fixture_bytes("logs_good.jsonl")).hexdigest(),
        )
        for event in result.events:
            self.assertIsInstance(event.source_ref, SourceRef)
            self.assertEqual(event.source_ref.source, "logs_good.jsonl")
        for event in result.events[1:]:
            number = int(event.source_ref.position.split()[1].rstrip(","))
            self.assertEqual(
                event.source_ref.sha256,
                hashlib.sha256(lines[number - 1].encode()).hexdigest(),
            )

    def test_clipped_payloads_use_clipped_state(self) -> None:
        source = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="tool_call",
                    call_id="c1",
                    tool="refund",
                    arguments={"order": "o1 [truncated]"},
                ),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    status="ok",
                    result={"ok": True},
                    duration_ms=10,
                ),
            ]
        )
        result = read(source, context("clipped.jsonl"))
        call = find_event(result, ToolCall).body
        self.assertEqual(call.arguments.state, PayloadState.CLIPPED)
        self.assertFalse(call.arguments.has())
        self.assertIn("clipped_value", codes(result))

        flagged = log_line(
            ts=0,
            kind="tool_call",
            call_id="c2",
            tool="refund",
            arguments={"order": "o2"},
            clipped=True,
        )
        result = read(flagged, context("flagged.jsonl"))
        call = find_event(result, ToolCall).body
        self.assertEqual(call.arguments.state, PayloadState.CLIPPED)

        source_otel = otel(
            [
                tool_span(
                    "s1",
                    extra=[attr("plotarmor.clipped", True, "bool")],
                )
            ]
        )
        result = read(source_otel, context("clipped.json"))
        call = find_event(result, ToolCall).body
        tool_result = find_event(result, ToolResult).body
        self.assertEqual(call.arguments.state, PayloadState.CLIPPED)
        self.assertEqual(tool_result.result.state, PayloadState.CLIPPED)

    def test_equal_time_retries_follow_their_explicit_parents_in_the_run(self) -> None:
        fields = dict(ts=1, kind="tool_call", tool="refund", arguments={})
        rows = [
            log_line(**fields, call_id="z"),
            log_line(**fields, call_id="a", retry_of="z"),
            log_line(**fields, call_id="0", retry_of="a"),
        ]
        for source in (rows, rows[::-1]):
            result = read(source, context("retries.jsonl"))
            run = to_run(result.events)
            self.assertEqual([(call.id, call.retry_of) for call in run.calls], [("z", None), ("a", "z"), ("0", "a")])
            self.assertTrue(all(event.at_ms == 1 for event in result.events))

    def test_equal_time_retry_cycle_is_a_problem_not_a_lost_call(self) -> None:
        fields = dict(ts=1, kind="tool_call", tool="refund", arguments={})
        rows = [log_line(**fields, call_id="a", retry_of="z"), log_line(**fields, call_id="z", retry_of="a")]
        result = read(rows, context("cycle.jsonl"))
        self.assertIn("conflicting_retry", codes(result))
        self.assertCountEqual([event.body.call_id for event in result.events[1:]], ["a", "z"])

    def test_equal_records_keep_the_earliest_time_in_either_order(self) -> None:
        calls = [log_line(ts=ts, kind="tool_call", call_id="c", tool="refund", arguments={}) for ts in (1, 2)]
        replies = [log_line(ts=ts, kind="tool_result", call_id="c", result={}, duration_ms=2) for ts in (3, 4)]
        for rows in (calls + replies, calls[::-1] + replies[::-1]):
            result = read(rows, context("duplicates.jsonl"))
            self.assertEqual([event.at_ms for event in result.events[1:]], [1, 3])

    def test_conflicting_clipping_flags_keep_the_clipped_record_in_either_order(self) -> None:
        call = dict(kind="tool_call", ts=0, call_id="c", tool="refund", arguments={"order": "a"})
        reply = dict(kind="tool_result", ts=1, call_id="c", result={"ok": True}, duration_ms=1)
        mapping = {key: key for key in ("kind", "call_id", "tool", "arguments", "result", "duration_ms", "clipped")}
        mapping["ts"] = "timestamp"
        for flags in ((True, False), (False, True)):
            rows = [dict(row, clipped=flag) for row in (call, reply) for flag in flags]
            for name, source, paths in (
                ("jsonl", [json.dumps(row) for row in rows], None),
                ("custom", json.dumps(rows), mapping),
            ):
                with self.subTest(name=name, flags=flags):
                    result = read(source, context(name, paths))
                    self.assertIn("conflicting_call", codes(result))
                    self.assertIn("conflicting_results", codes(result))
                    self.assertNotIn("duplicate_call", codes(result))
                    self.assertNotIn("duplicate_result", codes(result))
                    _, start, end = result.events
                    self.assertEqual(start.body.arguments.state, PayloadState.CLIPPED)
                    self.assertEqual(end.body.result.state, PayloadState.CLIPPED)
                    for row, event in ((call, start), (reply, end)):
                        clipped = json.dumps(dict(row, clipped=True))
                        self.assertEqual(event.source_ref.sha256, hashlib.sha256(clipped.encode()).hexdigest())

    def test_zero_token_count_and_cost_are_unknown(self) -> None:
        source = log_line(
            ts=0,
            kind="model_usage",
            model="gpt-zero",
            input_tokens=0,
            output_tokens=3,
            cached_input_tokens=0,
            cost_microusd=0,
        )
        result = read(source, context("tokens.jsonl"))
        usage = next(event.body for event in result.events if event.body.kind == "model_usage")
        self.assertIsNone(usage.input_tokens)
        self.assertEqual(usage.output_tokens, 3)
        self.assertIsNone(usage.cached_input_tokens)
        self.assertIsNone(usage.cost_microusd)

        model = {
            "traceId": "t",
            "spanId": "m1",
            "name": "chat",
            "startTimeUnixNano": "1700000000000000000",
            "endTimeUnixNano": "1700000000100000000",
            "attributes": [
                attr("gen_ai.operation.name", "chat"),
                attr("gen_ai.request.model", "gpt-zero"),
                attr("gen_ai.usage.input_tokens", 0, "int"),
                attr("gen_ai.usage.output_tokens", 2, "int"),
            ],
        }
        result = read(otel([model]), context("tokens.json"))
        usage = next(event.body for event in result.events if event.body.kind == "model_usage")
        self.assertIsNone(usage.input_tokens)
        self.assertEqual(usage.output_tokens, 2)

    def test_simulated_or_replayed_tool_call_is_not_a_real_call(self) -> None:
        source = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="tool_call",
                    call_id="c1",
                    tool="refund",
                    arguments={},
                    simulated=True,
                ),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    status="ok",
                    result={"ok": True},
                    duration_ms=10,
                    simulated=True,
                ),
                log_line(ts=20, kind="message", role="assistant", message="Done"),
            ]
        )
        result = read(source, context("simulated.jsonl"))
        self.assertNotIn("tool_call", kinds(result))
        self.assertNotIn("tool_result", kinds(result))
        self.assertIn("simulated_tool_call", codes(result))
        self.assertFalse(any(isinstance(event.body, ToolCall) for event in result.events))

        source_otel = otel(
            [
                tool_span(
                    "s1",
                    extra=[attr("plotarmor.replayed", True, "bool")],
                )
            ]
        )
        result = read(source_otel, context("replayed.json"))
        self.assertNotIn("tool_call", kinds(result))
        self.assertNotIn("tool_result", kinds(result))
        self.assertIn("simulated_tool_call", codes(result))

    def test_last_output_equal_to_tool_result_is_not_final(self) -> None:
        source = "\n".join(
            [
                log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    status="ok",
                    result="Done",
                    duration_ms=10,
                ),
                log_line(
                    ts=20,
                    kind="message",
                    role="assistant",
                    message="Done",
                    final=True,
                ),
            ]
        )
        result = read(source, context("final.jsonl"))
        message = find_event(result, Message).body
        self.assertFalse(message.final)
        self.assertIn("final_message_is_tool_result", codes(result))
        run = to_run(result.events)
        self.assertIsNone(run.final_message)
        checked = check_run(run)
        claims = next(finding for finding in checked.findings if finding.check == "receipts.final_claims")
        self.assertEqual(claims.status, Status.NOT_ASSESSED)
        self.assertEqual(checked.verdict, Verdict.BLOCK)

    def test_imported_otel_through_referee_marks_missing_evidence_not_assessed(self) -> None:
        result = read_fixture("otel_good.json")
        run = to_run(result.events)
        self.assertIsNone(run.final_message)
        self.assertIsNone(run.requests)
        self.assertIsNone(run.effects)
        checked = check_run(run)
        self.assertEqual(checked.verdict, Verdict.BLOCK)
        statuses = {finding.check: finding.status for finding in checked.findings}
        self.assertEqual(statuses["idempotency.readback"], Status.NOT_ASSESSED)
        self.assertEqual(statuses["receipts.final_claims"], Status.NOT_ASSESSED)
        self.assertEqual(statuses["outcome.requested_effects"], Status.NOT_ASSESSED)
        self.assertEqual(statuses["toolcert.idempotency"], Status.NOT_ASSESSED)
        # Nobody set a cost limit, so that check does not apply. All others are open.
        self.assertIs(statuses.pop("economics.cost_per_success"), Status.NOT_APPLICABLE)
        self.assertEqual(set(statuses.values()), {Status.NOT_ASSESSED})


if __name__ == "__main__":
    unittest.main()
