from __future__ import annotations

import json
import unittest

from plotarmor.ingest import Format, ImportContext, read
from plotarmor.schema import (
    Message,
    ModelUsage,
    PayloadState,
    ResultStatus,
    ToolCall,
    ToolResult,
)
from tests.ingest.support import RUN_CONTEXT, context
from tests.ingest.test_damage import attr, log_line, otel, span, tool_span


def kinds(result) -> list[str]:
    return [event.body.kind for event in result.events]


def codes(result) -> list[str]:
    return [problem.code for problem in result.problems]


def model_with_output(call_id: str = "call-9") -> dict:
    output = json.dumps(
        [{"role": "assistant", "parts": [{"type": "tool_call", "id": call_id, "name": "refund"}]}]
    )
    return span(
        "model-1",
        [
            attr("gen_ai.operation.name", "chat"),
            attr("gen_ai.request.model", "gpt-test"),
            attr("gen_ai.output.messages", output),
        ],
    )


class Review2Test(unittest.TestCase):
    def test_b1_deep_log_arguments_do_not_recurse_and_problem_is_reported(self) -> None:
        nested = '{"n":' * 500 + "1" + "}" * 500
        deep_line = (
            '{"ts":0,"kind":"tool_call","call_id":"deep-1","tool":"refund","arguments":'
            + nested
            + "}"
        )
        normal = log_line(ts=10, kind="tool_call", call_id="ok-1", tool="refund", arguments={})
        result = read(deep_line + "\n" + normal, context("deep.jsonl"))
        self.assertEqual(result.format, Format.LOGS)
        self.assertIn("too_deep", codes(result))
        self.assertIn("ok-1", [getattr(event.body, "call_id", None) for event in result.events])

    def test_b1_deep_otlp_document_does_not_recurse_and_problem_is_reported(self) -> None:
        nested = '{"a":' * 600 + "1" + "}" * 600
        span_text = (
            '{"traceId":"trace-x","spanId":"s1","name":"execute_tool refund",'
            '"startTimeUnixNano":"1700000000000000000","endTimeUnixNano":"1700000000100000000",'
            '"attributes":['
            '{"key":"gen_ai.operation.name","value":{"stringValue":"execute_tool"}},'
            '{"key":"gen_ai.tool.name","value":{"stringValue":"refund"}},'
            '{"key":"gen_ai.tool.call.id","value":{"stringValue":"call-1"}},'
            '{"key":"gen_ai.tool.call.arguments","value":{"stringValue":"{}"}},'
            '{"key":"gen_ai.tool.call.result","value":{"stringValue":"{}"}}],'
            '"deep":' + nested + "}"
        )
        source = '{"resourceSpans":[{"scopeSpans":[{"spans":[' + span_text + "]}]}]}"
        result = read(source, context("deep.json"))
        self.assertEqual(result.format, Format.OTEL)
        self.assertIn("too_deep", codes(result))
        self.assertIn("tool_call", kinds(result))

    def test_b2_two_trace_ids_refuse_and_named_trace_is_imported(self) -> None:
        first = tool_span("s1", call_id="c1")
        first["traceId"] = "trace-a"
        second = tool_span("s2", call_id="c2")
        second["traceId"] = "trace-b"
        source = otel([first, second])
        result = read(source, context("two.json"))
        self.assertEqual(result.format, Format.OTEL)
        self.assertEqual(result.events, ())
        conflicts = [problem for problem in result.problems if problem.code == "multiple_traces"]
        self.assertEqual(len(conflicts), 1)
        self.assertIn("trace-a", conflicts[0].message)
        self.assertIn("trace-b", conflicts[0].message)

        selected = read(source, ImportContext(RUN_CONTEXT, "two.json", trace_id="trace-b"))
        calls = [event.body.call_id for event in selected.events if isinstance(event.body, ToolCall)]
        self.assertEqual(calls, ["c2"])
        self.assertNotIn("multiple_traces", codes(selected))

        missing = read(source, ImportContext(RUN_CONTEXT, "two.json", trace_id="trace-z"))
        self.assertEqual(missing.events, ())
        self.assertTrue(any(problem.code == "trace_not_found" for problem in missing.problems))

    def test_b3_model_output_links_tool_call_even_when_span_is_sibling(self) -> None:
        model = model_with_output("call-9")
        sibling = tool_span("s2", call_id="call-9")
        result = read(otel([model, sibling]), context("sibling.json"))
        usage = next(event.body for event in result.events if isinstance(event.body, ModelUsage))
        self.assertIn("call-9", usage.chose)
        self.assertNotIn("tool_call_without_span", codes(result))

    def test_b3_model_output_without_execution_span_reports_problem(self) -> None:
        model = model_with_output("call-9")
        result = read(otel([model]), context("missing-span.json"))
        usage = next(event.body for event in result.events if isinstance(event.body, ModelUsage))
        self.assertIn("call-9", usage.chose)
        missing = [problem for problem in result.problems if problem.code == "tool_call_without_span"]
        self.assertEqual(len(missing), 1)
        self.assertIn("call-9", missing[0].message)

    def test_only_structured_assistant_parts_count_as_tool_choices(self) -> None:
        quoted = {"type": "tool_call", "id": "quoted"}
        actual = {"type": "tool_call", "id": "real", "arguments": {"example": quoted}}
        output = [
            {"role": "assistant", "content": json.dumps(quoted)},
            {"role": "assistant", "parts": [{"type": "text", "content": json.dumps(quoted)}, actual]},
            {"role": "user", "parts": [quoted]},
        ]
        model = span(
            "model",
            [
                attr("gen_ai.operation.name", "chat"),
                attr("gen_ai.request.model", "demo"),
                attr("gen_ai.output.messages", json.dumps(output)),
            ],
            events=[{"name": "gen_ai.assistant.message", "attributes": [attr("content", json.dumps(quoted))]}],
        )
        result = read(otel([model, tool_span("s1", call_id="real")]), context("choices.json"))
        usage = next(event.body for event in result.events if isinstance(event.body, ModelUsage))
        self.assertEqual(usage.chose, ("real",))
        self.assertNotIn("tool_call_without_span", codes(result))
        messages = [event.body.content.value for event in result.events if isinstance(event.body, Message)]
        self.assertIn(json.dumps(quoted), messages)

    def test_b4_conflicting_message_and_final_messages(self) -> None:
        same_id = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="message",
                    message_id="m1",
                    role="assistant",
                    message="First",
                    final=True,
                ),
                log_line(
                    ts=0,
                    kind="message",
                    message_id="m1",
                    role="assistant",
                    message="Second",
                    final=True,
                ),
            ]
        )
        result = read(same_id, context("same-id.jsonl"))
        messages = [event.body for event in result.events if isinstance(event.body, Message)]
        self.assertEqual(len(messages), 1)
        self.assertFalse(messages[0].final)
        self.assertTrue(any("conflict" in problem.code for problem in result.problems))

        same_time = "\n".join(
            [
                log_line(ts=0, kind="message", role="assistant", message="First", final=True),
                log_line(ts=0, kind="message", role="assistant", message="Second", final=True),
            ]
        )
        result = read(same_time, context("same-time.jsonl"))
        messages = [event.body for event in result.events if isinstance(event.body, Message)]
        self.assertTrue(messages)
        self.assertFalse(any(message.final for message in messages))
        self.assertTrue(any("conflict" in problem.code for problem in result.problems))

        equal = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="message",
                    message_id="m2",
                    role="assistant",
                    message="Same",
                    final=True,
                ),
                log_line(
                    ts=0,
                    kind="message",
                    message_id="m2",
                    role="assistant",
                    message="Same",
                    final=True,
                ),
            ]
        )
        result = read(equal, context("equal.jsonl"))
        messages = [event.body for event in result.events if isinstance(event.body, Message)]
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].final)
        self.assertFalse(any("conflict" in problem.code for problem in result.problems))

    def test_b4_conflicting_usage_id_keeps_one_and_reports_conflict(self) -> None:
        source = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="model_usage",
                    usage_id="u1",
                    model="gpt-test",
                    input_tokens=10,
                    output_tokens=2,
                ),
                log_line(
                    ts=0,
                    kind="model_usage",
                    usage_id="u1",
                    model="gpt-test",
                    input_tokens=11,
                    output_tokens=2,
                ),
            ]
        )
        result = read(source, context("usage.jsonl"))
        usages = [event.body for event in result.events if isinstance(event.body, ModelUsage)]
        self.assertEqual(len(usages), 1)
        conflicts = [problem for problem in result.problems if problem.code == "conflicting_usage"]
        self.assertEqual(len(conflicts), 1)
        self.assertIn("u1", conflicts[0].message)

        equal = "\n".join(
            [
                log_line(ts=0, kind="model_usage", usage_id="u2", model="gpt-test", input_tokens=5),
                log_line(ts=0, kind="model_usage", usage_id="u2", model="gpt-test", input_tokens=5),
            ]
        )
        result = read(equal, context("usage-equal.jsonl"))
        usages = [event.body for event in result.events if isinstance(event.body, ModelUsage)]
        self.assertEqual(len(usages), 1)
        self.assertFalse(any(problem.code == "conflicting_usage" for problem in result.problems))

    def test_smaller_exception_on_ok_span_keeps_result_with_problem(self) -> None:
        item = tool_span("s1", call_id="call-1", result='{"ok":true}', status=1)
        item["events"] = [
            {
                "name": "exception",
                "timeUnixNano": "1700000000050000000",
                "attributes": [
                    attr("exception.type", "Boom"),
                    attr("exception.message", "boom"),
                ],
            }
        ]
        result = read(otel([item]), context("exception.json"))
        tool_result = next(event.body for event in result.events if isinstance(event.body, ToolResult))
        self.assertEqual(tool_result.status, ResultStatus.OK)
        self.assertEqual(tool_result.result.value, {"ok": True})
        self.assertTrue(any("conflict" in problem.code for problem in result.problems))

    def test_smaller_redacted_placeholder_is_not_complete(self) -> None:
        source = log_line(
            ts=0,
            kind="tool_call",
            call_id="c1",
            tool="refund",
            arguments={"order": "[redacted]", "amount": 10},
        )
        result = read(source, context("redacted.jsonl"))
        call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
        self.assertEqual(call.arguments.state, PayloadState.REDACTED)
        self.assertFalse(call.arguments.has("order"))
        self.assertIn("redacted_value", codes(result))

    def test_smaller_iso_time_without_zone_is_a_problem(self) -> None:
        source = log_line(
            ts="2024-01-01T00:00:00",
            kind="tool_call",
            call_id="c1",
            tool="refund",
            arguments={},
        )
        result = read(source, context("naive-time.jsonl"))
        event = next(event for event in result.events if isinstance(event.body, ToolCall))
        self.assertIsNone(event.at_ms)
        self.assertIn("invalid_timestamp", codes(result))

    def test_smaller_requests_with_only_invalid_items_stay_unknown(self) -> None:
        bad_requests = log_line(
            ts=0,
            kind="requests",
            requests=[{"id": "only-an-id"}],
        )
        result = read(bad_requests, context("bad-requests.jsonl"))
        self.assertEqual(result.events, ())
        self.assertIn("invalid_requests", codes(result))

        source = "\n".join(
            [
                log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                log_line(ts=10, kind="requests", requests=[{"id": "only-an-id"}]),
            ]
        )
        result = read(source, context("bad-requests.jsonl"))
        self.assertIsNone(result.events[0].body.context.requests)


if __name__ == "__main__":
    unittest.main()
