from __future__ import annotations

import hashlib
import json
import unittest

from plotarmor.contract import canonical_json
from plotarmor.ingest import (
    Capability,
    Format,
    ImportContext,
    Place,
    Status,
    read,
    validate_mapping,
)
from plotarmor.schema import (
    Delegation,
    EffectsRead,
    Message,
    ModelUsage,
    PayloadState,
    ResultStatus,
    Role,
    ToolCall,
    ToolResult,
)
from tests.ingest.support import RUN_CONTEXT, context


def otel(spans: list[dict]) -> str:
    return json.dumps(
        {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": spans}]}]}
    )


def attr(key: str, value, kind: str = "string") -> dict:
    if kind == "int":
        return {"key": key, "value": {"intValue": str(value)}}
    if kind == "bool":
        return {"key": key, "value": {"boolValue": bool(value)}}
    return {"key": key, "value": {"stringValue": value}}


def span(
    span_id: str | None,
    attrs: list[dict],
    *,
    parent: str | None = None,
    start: str = "1700000000000000000",
    end: str | None = "1700000000100000000",
    status: int | str | None = 1,
    events: list[dict] | None = None,
    name: str = "span",
) -> dict:
    item: dict = {
        "traceId": "trace-x",
        "name": name,
        "startTimeUnixNano": start,
        "attributes": attrs,
    }
    if span_id is not None:
        item["spanId"] = span_id
    if parent is not None:
        item["parentSpanId"] = parent
    if end is not None:
        item["endTimeUnixNano"] = end
    if status is not None:
        item["status"] = {"code": status}
    if events is not None:
        item["events"] = events
    return item


def tool_span(
    span_id: str,
    *,
    tool: str | None = "refund",
    call_id: str | None = "call-1",
    arguments: str = '{"order":"o1"}',
    result: str | None = '{"ok":true}',
    start: str = "1700000000000000000",
    end: str | None = "1700000000100000000",
    parent: str | None = None,
    status: int | str | None = 1,
    extra: list[dict] | None = None,
) -> dict:
    attrs = [attr("gen_ai.operation.name", "execute_tool")]
    if tool is not None:
        attrs.append(attr("gen_ai.tool.name", tool))
    if call_id is not None:
        attrs.append(attr("gen_ai.tool.call.id", call_id))
    if arguments is not None:
        attrs.append(attr("gen_ai.tool.call.arguments", arguments))
    if result is not None:
        attrs.append(attr("gen_ai.tool.call.result", result))
    if extra:
        attrs.extend(extra)
    return span(span_id, attrs, parent=parent, start=start, end=end, status=status)


def log_line(**fields) -> str:
    return json.dumps(fields, separators=(",", ":"))


def kinds(result) -> list[str]:
    return [event.body.kind for event in result.events]


def codes(result) -> list[str]:
    return [problem.code for problem in result.problems]


def events_without_source(events) -> list[dict]:
    out = []
    for event in events:
        data = event.to_dict()
        data.pop("source_ref", None)
        out.append(data)
    return out


class DetectionAndMappingTest(unittest.TestCase):
    def test_detection_refuses_unclear_source_with_reason_and_place(self) -> None:
        cases = [
            ("", "empty"),
            ("just some words\nwithout json", "not valid JSON"),
            ('{"a": 1}', "custom mapping"),
            ("[1, 2, 3]", "custom mapping"),
            ("{}\n{}\nnot json at all\nmore bad text\nstill bad\nbad\n", "JSON Lines"),
        ]
        for source, text in cases:
            with self.subTest(source=source):
                result = read(source, context("unclear.txt"))
                self.assertIsNone(result.format)
                self.assertIn(text, result.reason)
                self.assertEqual(result.events, ())
                self.assertEqual([problem.code for problem in result.problems], ["unclear_format"])
                problem = result.problems[0]
                self.assertEqual(problem.place, Place(1, 1, "$"))
                self.assertEqual(result.capabilities.supported, frozenset())
                self.assertEqual(len(result.capabilities.gaps), len(Capability))
                self.assertTrue(all(gap.cause == "format" for gap in result.capabilities.gaps))
                self.assertTrue(all(gap.status is Status.NOT_ASSESSED for gap in result.capabilities.gaps))

    def test_detection_explains_each_choice(self) -> None:
        result = read(otel([tool_span("s1")]), context("x.json"))
        self.assertEqual(result.format, Format.OTEL)
        self.assertIn("resourceSpans", result.reason)
        result = read(log_line(ts=0, kind="mystery"), context("x.jsonl"))
        self.assertEqual(result.format, Format.LOGS)
        self.assertIn("JSON object", result.reason)
        result = read('[{"type":"tool_call"}]', context("x.json", {"type": "kind"}))
        self.assertEqual(result.format, Format.CUSTOM)
        self.assertIn("mapping", result.reason)

    def test_malformed_lines_still_detect_logs_when_most_lines_are_objects(self) -> None:
        source = "\n".join(
            [
                log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                "not-json",
                log_line(ts=10, kind="tool_result", call_id="c1", result={"ok": True}, duration_ms=10),
                log_line(ts=20, kind="mystery"),
            ]
        )
        result = read(source, context("x.jsonl"))
        self.assertEqual(result.format, Format.LOGS)
        self.assertIn("damaged", result.reason)
        self.assertIn("malformed_line", codes(result))
        self.assertIn("ToolCall", [type(event.body).__name__ for event in result.events])

    def test_invalid_encoding_is_a_problem_not_a_crash(self) -> None:
        result = read(b"{\xff}", context("bad.txt"))
        self.assertIsNone(result.format)
        self.assertEqual(codes(result), ["invalid_encoding"])
        self.assertEqual(result.problems[0].place, Place(1, 2, "$"))
        self.assertEqual(result.events, ())

    def test_mapping_is_checked_before_use(self) -> None:
        invalid = [
            None,
            {},
            {"field": "not_a_field"},
            {"field": 3},
            {"": "kind"},
            {"$.types": "kind", "kind": "kind"},
            {"$": "kind"},
            {"bad..path": "kind"},
            {"record.kind": "role"},
        ]
        for mapping in invalid:
            with self.subTest(mapping=mapping):
                with self.assertRaises(ValueError):
                    validate_mapping(mapping)
        valid = validate_mapping({"$.payload.kind": "kind", "payload.tool": "tool"})
        self.assertEqual(valid, {"kind": "payload.kind", "tool": "payload.tool"})
        with self.assertRaises(ValueError):
            read(b"not json", ImportContext(RUN_CONTEXT, "x.json", mapping={"x": "bad"}))

    def test_log_and_custom_records_cannot_join_calls_across_traces(self) -> None:
        call = dict(kind="tool_call", call_id="c", tool="refund", arguments={})
        reply = dict(kind="tool_result", call_id="c", result={"ok": True})
        mapping = {key: key for key in ("kind", "tool", "call_id", "arguments", "result")}
        rows = [dict(call, trace_id="A"), dict(reply, trace_id="B"), reply]
        nested = [dict(call, meta={"trace": "A"}), dict(reply, meta={"trace": "B"}), reply]
        wrapped = [log_line(traceId="A", body=json.dumps(call)), log_line(traceId="B", body=json.dumps(reply))]
        for name, source, paths in (
            ("logs", [json.dumps(row) for row in rows], None),
            ("wrapped", [*wrapped, json.dumps(reply)], None),
            ("custom", json.dumps(rows), mapping),
            ("mapped", json.dumps(nested), {**mapping, "meta.trace": "trace_id"}),
        ):
            with self.subTest(name=name):
                mixed = read(source, context(name, paths))
                self.assertEqual(mixed.events, ())
                self.assertIn("multiple_traces", codes(mixed))
                selected = read(source, ImportContext(RUN_CONTEXT, name, paths, trace_id="A"))
                self.assertEqual(kinds(selected), ["run_started", "tool_call"])
                self.assertIn("missing_trace_id", codes(selected))
                self.assertIn("call_without_result", codes(selected))
                missing = read(source, ImportContext(RUN_CONTEXT, name, paths, trace_id="C"))
                self.assertEqual(missing.events, ())
                self.assertIn("trace_not_found", codes(missing))

    def test_conflicting_trace_labels_do_not_supply_a_result(self) -> None:
        call = log_line(trace_id="A", kind="tool_call", call_id="c", tool="refund", arguments={})
        reply = dict(trace_id="A", kind="tool_result", call_id="c", result={})
        for line in (log_line(traceId="B", **reply), log_line(trace_id="B", body=json.dumps(reply))):
            result = read([call, line], ImportContext(RUN_CONTEXT, trace_id="A"))
            self.assertIn("conflicting_trace_id", codes(result))
            self.assertNotIn("tool_result", kinds(result))

    def test_otel_trace_aliases_must_agree_before_duplicate_selection(self) -> None:
        good = dict(tool_span("same", call_id="kept"), traceId="A", trace_id="A")
        bad = dict(tool_span("same", call_id="wrong"), traceId="A", trace_id="B")
        for spans in ([bad, good], [good, bad]):
            result = read(otel(spans), ImportContext(RUN_CONTEXT, trace_id="A"))
            self.assertIn("conflicting_trace_id", codes(result))
            self.assertNotIn("conflicting_duplicate_span", codes(result))
            calls = [e.body.call_id for e in result.events if isinstance(e.body, ToolCall)]
            self.assertEqual(calls, ["kept"])
        for requested in (None, "A", "B"):
            result = read(otel([bad]), ImportContext(RUN_CONTEXT, trace_id=requested))
            self.assertIn("conflicting_trace_id", codes(result))
            self.assertEqual(result.events, ())

    def test_otel_without_any_trace_id_cannot_assign_spans_to_one_run(self) -> None:
        unnamed = tool_span("unknown")
        del unnamed["traceId"]
        result = read(otel([unnamed]), ImportContext(RUN_CONTEXT))
        self.assertIn("missing_trace_id", codes(result))
        self.assertEqual(result.events, ())

    def test_log_trace_selection_precedes_simulation_and_clock_checks(self) -> None:
        call = dict(kind="tool_call", call_id="c", tool="refund", arguments={})
        source = [
            log_line(trace_id="A", ts=0, **call),
            log_line(trace_id="B", ts=9, simulated=True, **call),
            log_line(trace_id="A", ts=1, kind="tool_result", call_id="c", result={}, duration_ms=1),
        ]
        result = read(source, ImportContext(RUN_CONTEXT, trace_id="A"))
        self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
        self.assertEqual(result.problems, ())
        self.assertEqual(result.events[-1].source_ref.position, "line 3")

    def test_custom_mapping_reads_nested_paths(self) -> None:
        mapping = {
            "payload.kind": "kind",
            "payload.tool": "tool",
            "payload.args": "arguments",
            "meta.call": "call_id",
            "meta.at": "timestamp",
            "payload.result": "result",
            "payload.ms": "duration_ms",
        }
        source = json.dumps(
            [
                {
                    "payload": {"kind": "tool_call", "tool": "refund", "args": {"order": "o1"}},
                    "meta": {"call": "c1", "at": 1000},
                },
                {
                    "payload": {"kind": "tool_result", "result": {"ok": True}, "ms": 25},
                    "meta": {"call": "c1", "at": 1025},
                },
            ]
        )
        result = read(source, context("nested.json", mapping))
        self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
        call = result.events[1].body
        self.assertEqual(call.arguments.value, {"order": "o1"})
        self.assertEqual(result.problems, ())


class EmbeddedJsonTest(unittest.TestCase):
    def test_embedded_json_in_wrapper_and_payload_strings_is_parsed(self) -> None:
        wrapper = json.dumps(
            {
                "kind": "tool_call",
                "call_id": "c1",
                "tool": "refund",
                "arguments": '{"order":"o1"}',
            }
        )
        source = "\n".join(
            [
                log_line(ts=0, level="info", msg=wrapper),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    status="ok",
                    result='{"ok":true}',
                    duration_ms=10,
                ),
            ]
        )
        result = read(source, context("x.jsonl"))
        self.assertEqual(result.problems, ())
        call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
        tool_result = next(event.body for event in result.events if isinstance(event.body, ToolResult))
        self.assertEqual(call.arguments.value, {"order": "o1"})
        self.assertEqual(tool_result.result.value, {"ok": True})

    def test_invalid_embedded_json_in_arguments_keeps_raw_value_and_problem(self) -> None:
        source = log_line(
            ts=0,
            kind="tool_call",
            call_id="c1",
            tool="refund",
            arguments='{"order":',
        )
        result = read(source, context("x.jsonl"))
        self.assertIn("invalid_embedded_json", codes(result))
        problem = next(p for p in result.problems if p.code == "invalid_embedded_json")
        self.assertEqual(problem.place.path, "line[1].arguments")
        self.assertEqual(problem.sha256, hashlib.sha256(source.encode()).hexdigest())
        call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
        self.assertEqual(call.arguments.value, '{"order":')
        self.assertEqual(call.arguments.state, PayloadState.COMPLETE)

    def test_embedded_json_in_unknown_outer_log_kind_is_still_read(self) -> None:
        embedded = json.dumps({"kind": "message", "role": "assistant", "content": "wrapped"})
        source = log_line(ts=0, event="log", message=embedded)
        result = read(source, context("x.jsonl"))
        self.assertEqual(result.problems, ())
        self.assertEqual(kinds(result), ["run_started", "message"])
        message = next(event.body for event in result.events if isinstance(event.body, Message))
        self.assertEqual(message.content.value, "wrapped")

    def test_invalid_embedded_wrapper_keeps_reference_and_later_lines(self) -> None:
        source = "\n".join(
            [
                log_line(ts=0, level="warn", msg='{"kind":"tool_call"'),
                log_line(ts=10, kind="tool_call", call_id="c1", tool="refund", arguments={"ok": True}),
            ]
        )
        result = read(source, context("x.jsonl"))
        malformed = [p for p in result.problems if p.code == "invalid_embedded_json"]
        self.assertEqual(len(malformed), 1)
        self.assertEqual(malformed[0].place.line, 1)
        self.assertEqual(malformed[0].sha256, hashlib.sha256(source.splitlines()[0].encode()).hexdigest())
        self.assertIn("c1", [getattr(e.body, "call_id", None) for e in result.events])


class MissingAndDamageTest(unittest.TestCase):
    def test_decoder_depth_limit_is_a_problem_and_later_lines_still_import(self) -> None:
        nested = "[" * 1100 + "0" + "]" * 1100
        deep = '{"kind":"tool_call","tool":"refund","arguments":' + nested + "}"
        good = log_line(ts=1, kind="tool_call", call_id="next", tool="refund", arguments={})
        mapping = {key: key for key in ("kind", "tool", "arguments")}
        for name, source, paths in (("jsonl", [deep, good], None), ("custom", deep, mapping)):
            with self.subTest(name=name):
                result = read(source, context(name, paths))
                problems = [problem for problem in result.problems if problem.code == "too_deep"]
                self.assertIn(hashlib.sha256(deep.encode()).hexdigest(), [p.sha256 for p in problems])
                if paths is None:
                    calls = [e.body.call_id for e in result.events if isinstance(e.body, ToolCall)]
                    self.assertIn("next", calls)

    def test_result_without_call_never_invents_a_call(self) -> None:
        source = log_line(
            ts=10,
            kind="tool_result",
            call_id="ghost",
            status="ok",
            result={"ok": True},
            duration_ms=5,
        )
        result = read(source, context("x.jsonl"))
        self.assertEqual([problem.code for problem in result.problems], ["result_without_call"])
        self.assertEqual(result.events, ())
        self.assertFalse(any(isinstance(event.body, ToolCall) for event in result.events))

    def test_call_without_result_stays_a_call_without_result(self) -> None:
        source = log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={"order": "o1"})
        result = read(source, context("x.jsonl"))
        self.assertEqual(kinds(result), ["run_started", "tool_call"])
        self.assertEqual(codes(result), ["call_without_result"])
        problem = result.problems[0]
        self.assertEqual(problem.place.path, "line[1]")
        self.assertEqual(problem.sha256, hashlib.sha256(source.encode()).hexdigest())
        self.assertFalse(any(isinstance(event.body, ToolResult) for event in result.events))

    def test_tool_result_without_identifier_is_a_problem(self) -> None:
        source = log_line(ts=0, kind="tool_result", result={"ok": True}, duration_ms=5)
        result = read(source, context("x.jsonl"))
        self.assertEqual(codes(result), ["missing_tool_call_id"])
        self.assertEqual(result.events, ())

    def test_missing_ids_get_deterministic_generated_ids(self) -> None:
        source = log_line(ts=0, kind="tool_call", tool="refund", arguments={"order": "o1"})
        first = read(source, context("x.jsonl"))
        second = read(source, context("x.jsonl"))
        self.assertEqual(set(codes(first)), {"missing_tool_call_id", "call_without_result"})
        call = next(event.body for event in first.events if isinstance(event.body, ToolCall))
        self.assertTrue(call.call_id.startswith("call-"))
        self.assertEqual(
            [event.to_dict() for event in first.events],
            [event.to_dict() for event in second.events],
        )

    def test_otel_missing_parent_and_call_id_are_problems_with_events_kept(self) -> None:
        source = otel([tool_span("s1", parent="missing-parent", call_id=None)])
        result = read(source, context("x.json"))
        self.assertIn("missing_parent", codes(result))
        self.assertIn("missing_tool_call_id", codes(result))
        self.assertIn("tool_call", kinds(result))
        self.assertIn("tool_result", kinds(result))
        call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
        self.assertTrue(call.call_id.startswith("call-"))
        self.assertEqual(
            call.call_id,
            next(
                event.body.call_id
                for event in read(source, context("x.json")).events
                if isinstance(event.body, ToolCall)
            ),
        )

    def test_spans_share_a_call_id_but_disagree_on_its_result(self) -> None:
        ok = tool_span("a", call_id="c")
        failed = tool_span("z", call_id="c", result=None, status=2)
        for spans in ([ok, failed], [failed, ok]):
            with self.subTest(first=spans[0]["spanId"]):
                result = read(otel(spans), context("conflicting.json"))
                self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
                self.assertIn("conflicting_results", codes(result))
                self.assertNotIn("result_without_call", codes(result))
                event = result.events[-1]
                self.assertEqual(event.body.call_id, "c")
                other = next(problem for problem in result.problems if problem.code == "conflicting_results")
                self.assertEqual(
                    {event.source_ref.sha256, other.sha256},
                    {hashlib.sha256(json.dumps(item).encode()).hexdigest() for item in spans},
                )
        duplicate = read(otel([ok, tool_span("b", call_id="c")]), context("duplicate.json"))
        self.assertIn("duplicate_result", codes(duplicate))
        self.assertNotIn("conflicting_results", codes(duplicate))
        self.assertNotIn("result_without_call", codes(duplicate))

    def test_conflicting_call_content_never_supplies_the_selected_calls_result(self) -> None:
        ok = tool_span("z", call_id="c", arguments='{"order":"a"}')
        failed = tool_span("a", call_id="c", arguments='{"order":"b"}', result=None, status=2)
        for spans in ([ok, failed], [failed, ok]):
            result = read(otel(spans), context("conflicting.json"))
            self.assertIn("conflicting_call", codes(result))
            self.assertIn("conflicting_results", codes(result))
            self.assertNotIn("result_without_call", codes(result))
            self.assertEqual(result.events[1].source_ref, result.events[2].source_ref)
        partial = read(otel([{**ok, "endTimeUnixNano": None}, failed]), context("partial.json"))
        self.assertIn("call_without_result", codes(partial))
        self.assertNotIn("tool_result", kinds(partial))

    def test_distinct_anonymous_executions_keep_their_own_ids_and_results(self) -> None:
        first = tool_span("s1", call_id=None, result="first")
        second = tool_span("s2", call_id=None, result="second", start="1700000000200000000", end="1700000000300000000")
        result = read(otel([first, second]), context("anonymous.json"))
        calls = [e.body.call_id for e in result.events if isinstance(e.body, ToolCall)]
        replies = [(e.body.call_id, e.body.result.value) for e in result.events if isinstance(e.body, ToolResult)]
        self.assertEqual(len(set(calls)), 2)
        self.assertEqual(replies, [(calls[0], "first"), (calls[1], "second")])
        self.assertEqual(codes(result), ["missing_tool_call_id", "missing_tool_call_id"])
        reverse = read(otel([second, first, first]), context("anonymous.json"))
        self.assertEqual(events_without_source(result.events), events_without_source(reverse.events))
        named = tool_span("explicit", call_id=calls[0])
        collision = read(otel([first, named]), context("anonymous.json"))
        ids = {e.body.call_id for e in collision.events if isinstance(e.body, ToolCall)}
        self.assertIn(calls[0], ids)
        self.assertEqual(len(ids), 2)

    def test_otel_missing_tool_name_does_not_make_a_call_for_its_result(self) -> None:
        source = otel([tool_span("s1", tool=None, call_id="call-noname")])
        result = read(source, context("x.json"))
        self.assertIn("missing_tool_name", codes(result))
        self.assertIn("result_without_call", codes(result))
        self.assertNotIn("tool_call", kinds(result))
        self.assertNotIn("tool_result", kinds(result))

    def test_open_tool_span_has_no_tool_result(self) -> None:
        source = otel([tool_span("s1", end=None, result='{"ok":true}')])
        result = read(source, context("x.json"))
        self.assertIn("partial_span", codes(result))
        self.assertIn("call_without_result", codes(result))
        self.assertEqual(kinds(result), ["run_started", "tool_call"])

    def test_clipped_value_is_a_problem_and_the_visible_value_is_kept(self) -> None:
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
                    result={"note": "clipped [clipped]"},
                    duration_ms=10,
                ),
            ]
        )
        result = read(source, context("x.jsonl"))
        clipped = [problem for problem in result.problems if problem.code == "clipped_value"]
        self.assertEqual(len(clipped), 2)
        self.assertTrue(any("arguments" in problem.place.path for problem in clipped))
        call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
        self.assertEqual(call.arguments.value, {"order": "o1 [truncated]"})
        self.assertEqual(call.arguments.state, PayloadState.CLIPPED)
        tool_result = next(event.body for event in result.events if isinstance(event.body, ToolResult))
        self.assertEqual(tool_result.result.value, {"note": "clipped [clipped]"})
        self.assertEqual(tool_result.result.state, PayloadState.CLIPPED)

    def test_duplicate_spans_are_reported_once_and_events_are_stable(self) -> None:
        good = tool_span("s1", call_id="call-1")
        source = otel([good, good])
        result = read(source, context("x.json"))
        self.assertEqual(codes(result).count("duplicate_span"), 1)
        single = read(otel([good]), context("x.json"))
        self.assertEqual(
            events_without_source(result.events),
            events_without_source(single.events),
        )

    def test_duplicate_spans_keep_clipping_and_the_source_of_the_selected_copy(self) -> None:
        complete = tool_span("s1")
        flagged = tool_span("s1")
        flagged["attributes"].insert(0, attr("plotarmor.clipped", True, "bool"))
        marked = tool_span("s1", result='{"zzz":"[truncated]"}')
        escaped = tool_span("s1", result=r'{"zzz":"\u005btruncated]"}')
        for clipped, arguments_state in (
            (flagged, PayloadState.CLIPPED),
            (marked, PayloadState.COMPLETE),
            (escaped, PayloadState.COMPLETE),
        ):
            digest = hashlib.sha256(json.dumps(clipped).encode()).hexdigest()
            for spans in ([complete, clipped], [clipped, complete]):
                with self.subTest(arguments=arguments_state, first=spans[0] is clipped):
                    result = read(otel(spans), context("span.json"))
                    self.assertIn("conflicting_duplicate_span", codes(result))
                    self.assertIn("clipped_value", codes(result))
                    self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
                    _, call, reply = result.events
                    self.assertEqual(call.body.arguments.state, arguments_state)
                    self.assertEqual(reply.body.result.state, PayloadState.CLIPPED)
                    self.assertEqual(call.source_ref.sha256, digest)
                    self.assertEqual(reply.source_ref.sha256, digest)

    def test_duplicate_spans_keep_the_copy_with_more_clipped_payloads(self) -> None:
        marker = '{"z":"[clipped]"}'
        args_only = tool_span("s1", arguments=marker)
        both = tool_span("s1", arguments=marker, result=marker)
        digest = hashlib.sha256(json.dumps(both).encode()).hexdigest()
        for spans in ([args_only, both], [both, args_only]):
            result = read(otel(spans), context("span.json"))
            self.assertIn("conflicting_duplicate_span", codes(result))
            self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
            _, call, reply = result.events
            self.assertEqual(call.body.arguments.state, PayloadState.CLIPPED)
            self.assertEqual(reply.body.result.state, PayloadState.CLIPPED)
            self.assertEqual(call.source_ref.sha256, digest)
            self.assertEqual(reply.source_ref.sha256, digest)

    def test_duplicate_spans_detect_clipped_marker_hidden_from_parsed_limit(self) -> None:
        complete = tool_span("s1")
        hidden = tool_span("s1", result=json.dumps({"z": [0] * 200 + ["\n[clipped]"]}))
        digest = hashlib.sha256(json.dumps(hidden).encode()).hexdigest()
        for spans in ([complete, hidden], [hidden, complete]):
            result = read(otel(spans), context("span.json"))
            self.assertIn("conflicting_duplicate_span", codes(result))
            self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
            _, call, reply = result.events
            self.assertEqual(call.body.arguments.state, PayloadState.COMPLETE)
            self.assertEqual(reply.body.result.state, PayloadState.CLIPPED)
            self.assertEqual(reply.source_ref.sha256, digest)

    def test_duplicate_spans_check_raw_and_parsed_markers_on_supported_aliases(self) -> None:
        complete = tool_span("s1")
        for result in ('{"zzz":"[clipped]"}', r'{"zzz":"\u005bclipped]"}'):
            clipped = span(
                "s1",
                [
                    attr("gen_ai.operation.name", "execute_tool"),
                    attr("gen_ai.tool.name", "refund"),
                    attr("gen_ai.tool.call.id", "call-1"),
                    attr("gen_ai.tool.arguments", '{"order":"o1"}'),
                    attr("gen_ai.tool.result", result),
                ],
            )
            digest = hashlib.sha256(json.dumps(clipped).encode()).hexdigest()
            for spans in ([complete, clipped], [clipped, complete]):
                with self.subTest(result=result, first=spans[0] is clipped):
                    result_data = read(otel(spans), context("span.json"))
                    self.assertIn("conflicting_duplicate_span", codes(result_data))
                    _, call, reply = result_data.events
                    self.assertEqual(reply.body.result.state, PayloadState.CLIPPED)
                    self.assertEqual(reply.source_ref.sha256, digest)

    def test_conflicting_alias_copy_does_not_replace_the_clipped_copy(self) -> None:
        marker_cases = ('{"z":"[clipped]"}', r'{"z":"\u005bclipped]"}')
        cases = []
        for marker in marker_cases:
            cases.append(("arguments", "gen_ai.tool.arguments", marker))
            for alias in ("gen_ai.tool.result", "gen_ai.tool.call.output", "gen_ai.tool.output"):
                cases.append(("result", alias, marker))
        self.assertEqual(len(cases), 8)
        for field, alias, marker in cases:
            conflict = tool_span("s", extra=[attr(alias, marker)])
            clipped = tool_span("s", arguments=marker) if field == "arguments" else tool_span("s", result=marker)
            digest = hashlib.sha256(json.dumps(clipped).encode()).hexdigest()
            for spans in ([conflict, clipped], [clipped, conflict]):
                with self.subTest(field=field, alias=alias, marker=marker, first=spans[0] is conflict):
                    result = read(otel(spans), context("conflict.json"))
                    self.assertIn("conflicting_tool_payload", codes(result))
                    self.assertIn("conflicting_duplicate_span", codes(result))
                    self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
                    _, call, reply = result.events
                    self.assertEqual(call.source_ref.sha256, digest)
                    self.assertEqual(reply.source_ref.sha256, digest)
                    if field == "arguments":
                        self.assertEqual(call.body.arguments.state, PayloadState.CLIPPED)
                        self.assertFalse(call.body.arguments.has())
                    else:
                        self.assertEqual(reply.body.result.state, PayloadState.CLIPPED)
                        self.assertFalse(reply.body.result.has())

    def test_otel_conflicting_tool_aliases_refuse_the_span(self) -> None:
        marker = '{"z":"[clipped]"}'
        cases = [
            ("arguments", tool_span("s", extra=[attr("gen_ai.tool.arguments", marker)])),
            ("result", tool_span("s", extra=[attr("gen_ai.tool.result", marker)])),
            (
                "arguments",
                tool_span("s", extra=[attr("gen_ai.tool.arguments", '{"order":"other"}')]),
            ),
            (
                "result",
                tool_span("s", extra=[attr("gen_ai.tool.output", '{"ok":false}')]),
            ),
        ]
        for field, item in cases:
            with self.subTest(field=field, attrs=item["attributes"]):
                result = read(otel([item]), context("ambiguous.json"))
                problems = [problem for problem in result.problems if problem.code == "conflicting_tool_payload"]
                self.assertEqual(len(problems), 1)
                self.assertIn(field, problems[0].place.path)
                self.assertEqual(result.events, ())

    def test_otel_equal_payload_aliases_import_once_with_their_state(self) -> None:
        marker = '{"z":"[clipped]"}'
        cases = (
            (marker, PayloadState.CLIPPED),
            ('{"ok":true}', PayloadState.COMPLETE),
        )
        for raw, state in cases:
            with self.subTest(raw=raw):
                item = tool_span("s", result=raw, extra=[attr("gen_ai.tool.result", raw)])
                result = read(otel([item]), context("equal.json"))
                self.assertNotIn("conflicting_tool_payload", codes(result))
                self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
                reply = result.events[2]
                self.assertEqual(reply.body.result.state, state)
                if state is PayloadState.CLIPPED:
                    self.assertFalse(reply.body.result.has())
                    self.assertIn("clipped_value", codes(result))
        formatted = tool_span("s", result='{"a":1}', extra=[attr("gen_ai.tool.result", '{ "a": 1 }')])
        result = read(otel([formatted]), context("equal.json"))
        self.assertNotIn("conflicting_tool_payload", codes(result))
        self.assertEqual(result.events[2].body.result.value, {"a": 1})

    def test_otel_supported_payload_aliases_import_with_their_state(self) -> None:
        marker = '{"z":"[clipped]"}'
        for alias in ("gen_ai.tool.call.arguments", "gen_ai.tool.arguments"):
            with self.subTest(alias=alias):
                item = tool_span("s1", arguments=None, extra=[attr(alias, marker)])
                result = read(otel([item]), context("arguments.json"))
                self.assertNotIn("conflicting_tool_payload", codes(result))
                call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
                self.assertEqual(call.arguments.state, PayloadState.CLIPPED)
                self.assertFalse(call.arguments.has())
        for alias in (
            "gen_ai.tool.call.result",
            "gen_ai.tool.result",
            "gen_ai.tool.call.output",
            "gen_ai.tool.output",
        ):
            with self.subTest(alias=alias):
                item = tool_span("s1", result=None, extra=[attr(alias, marker)])
                result = read(otel([item]), context("result.json"))
                self.assertNotIn("conflicting_tool_payload", codes(result))
                reply = next(event.body for event in result.events if isinstance(event.body, ToolResult))
                self.assertEqual(reply.result.state, PayloadState.CLIPPED)
                self.assertFalse(reply.result.has())

    def test_duplicate_spans_with_disjoint_clipped_payloads_are_refused(self) -> None:
        args_clipped = tool_span("s1", arguments='{"z":"[clipped]"}')
        result_clipped = tool_span("s1", result='{"z":"[clipped]"}')
        for spans in ([args_clipped, result_clipped], [result_clipped, args_clipped]):
            result = read(otel(spans), context("span.json"))
            self.assertIn("conflicting_duplicate_span", codes(result))
            self.assertNotIn("tool_call", kinds(result))
            self.assertNotIn("tool_result", kinds(result))

    def test_conflicting_duplicate_spans_choose_the_same_content_in_either_order(self) -> None:
        first = tool_span("s1", call_id="call-1", arguments='{"order":"aaa"}')
        second = tool_span("s1", call_id="call-1", arguments='{"order":"zzz"}')
        one = read(otel([first, second]), context("x.json"))
        two = read(otel([second, first]), context("x.json"))
        self.assertIn("conflicting_duplicate_span", codes(one))
        self.assertIn("conflicting_duplicate_span", codes(two))
        self.assertEqual(
            events_without_source(one.events),
            events_without_source(two.events),
        )

    def test_result_time_before_call_is_reordered_and_flagged(self) -> None:
        source = "\n".join(
            [
                log_line(ts=100, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                log_line(
                    ts=50,
                    kind="tool_result",
                    call_id="c1",
                    status="ok",
                    result={"ok": True},
                    duration_ms=10,
                ),
            ]
        )
        result = read(source, context("x.jsonl"))
        self.assertGreaterEqual(codes(result).count("clock_backwards"), 1)
        self.assertEqual(kinds(result), ["run_started", "tool_call", "tool_result"])
        call_event = next(event for event in result.events if isinstance(event.body, ToolCall))
        result_event = next(event for event in result.events if isinstance(event.body, ToolResult))
        self.assertLess(call_event.seq, result_event.seq)
        self.assertEqual((call_event.at_ms, result_event.at_ms), (100, 50))

    def test_custom_clock_runs_backwards_between_records(self) -> None:
        mapping = {
            "ts": "timestamp",
            "type": "kind",
            "id": "call_id",
            "tool": "tool",
            "args": "arguments",
        }
        source = json.dumps(
            [
                {"ts": 1000, "type": "tool_call", "id": "c1", "tool": "refund", "args": {}},
                {"ts": 500, "type": "tool_call", "id": "c2", "tool": "refund", "args": {}},
            ]
        )
        result = read(source, context("x.json", mapping))
        self.assertIn("clock_backwards", codes(result))
        backward = next(problem for problem in result.problems if problem.code == "clock_backwards")
        self.assertEqual(backward.place.path, "$[1]")


class PayloadAndCapabilityTest(unittest.TestCase):
    def test_large_arguments_and_results_use_too_large_with_hash(self) -> None:
        big_arguments = {"text": "x" * (256 * 1024 + 1)}
        big_result = {"text": "y" * (256 * 1024 + 1)}
        source = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="tool_call",
                    call_id="c1",
                    tool="refund",
                    arguments=big_arguments,
                ),
                log_line(
                    ts=10,
                    kind="tool_result",
                    call_id="c1",
                    result=big_result,
                    duration_ms=10,
                ),
            ]
        )
        result = read(source, context("x.jsonl"))
        self.assertEqual(result.problems, ())
        call = next(event.body for event in result.events if isinstance(event.body, ToolCall))
        tool_result = next(event.body for event in result.events if isinstance(event.body, ToolResult))
        self.assertEqual(call.arguments.state, PayloadState.TOO_LARGE)
        self.assertIsNone(call.arguments.value)
        self.assertEqual(
            call.arguments.sha256,
            hashlib.sha256(canonical_json(big_arguments).encode()).hexdigest(),
        )
        self.assertEqual(tool_result.result.state, PayloadState.TOO_LARGE)
        self.assertIsNone(tool_result.result.value)
        self.assertEqual(
            tool_result.result.sha256,
            hashlib.sha256(canonical_json(big_result).encode()).hexdigest(),
        )

    def test_unknown_tokens_stay_none_and_zero_means_unknown(self) -> None:
        source = "\n".join(
            [
                log_line(ts=0, kind="model_usage", model="gpt-unknown"),
                log_line(ts=10, kind="model_usage", model="gpt-zero", input_tokens=0, output_tokens=1),
            ]
        )
        result = read(source, context("x.jsonl"))
        usages = [event.body for event in result.events if isinstance(event.body, ModelUsage)]
        self.assertEqual([(u.model, u.input_tokens, u.output_tokens) for u in usages], [
            ("gpt-unknown", None, None),
            ("gpt-zero", None, 1),
        ])
        self.assertTrue(result.capabilities.has(Capability.TOKENS))

    def test_error_statuses_and_errors_capability(self) -> None:
        source = otel(
            [
                tool_span(
                    "s1",
                    call_id="call-timeout",
                    result=None,
                    status=2,
                    extra=[attr("error.type", "timeout"), attr("error.message", "deadline")],
                ),
                tool_span(
                    "s2",
                    call_id="call-denied",
                    result=None,
                    status="STATUS_CODE_ERROR",
                    extra=[attr("error.type", "permission_denied"), attr("error.message", "no")],
                ),
            ]
        )
        result = read(source, context("x.json"))
        results = {
            event.body.call_id: event.body
            for event in result.events
            if isinstance(event.body, ToolResult)
        }
        self.assertEqual(results["call-timeout"].status, ResultStatus.TIMEOUT)
        self.assertEqual(
            (results["call-timeout"].error.code, results["call-timeout"].error.message),
            ("timeout", "deadline"),
        )
        self.assertEqual(results["call-denied"].status, ResultStatus.ERROR)
        self.assertEqual(results["call-denied"].error.code, "permission_denied")
        self.assertTrue(result.capabilities.has(Capability.ERRORS))
        self.assertEqual(result.problems, ())

    def test_logs_errors_and_refusal_status(self) -> None:
        source = "\n".join(
            [
                log_line(ts=0, kind="tool_call", call_id="c1", tool="refund", arguments={}),
                log_line(
                    ts=5,
                    kind="tool_result",
                    call_id="c1",
                    status="error",
                    error={"code": "denied", "message": "no"},
                    duration_ms=5,
                ),
                log_line(ts=10, kind="tool_call", call_id="c2", tool="refund", arguments={}),
                log_line(ts=15, kind="tool_result", call_id="c2", status="refused", duration_ms=5),
            ]
        )
        result = read(source, context("x.jsonl"))
        results = [event.body for event in result.events if isinstance(event.body, ToolResult)]
        self.assertEqual(results[0].status, ResultStatus.ERROR)
        self.assertEqual((results[0].error.code, results[0].error.message), ("denied", "no"))
        self.assertEqual(results[1].status, ResultStatus.REFUSED)
        self.assertEqual((results[1].error.code, results[1].error.message), ("", ""))
        self.assertTrue(result.capabilities.has(Capability.ERRORS))

    def test_requests_and_effects_events_from_logs(self) -> None:
        source = "\n".join(
            [
                log_line(
                    ts=0,
                    kind="effects_read",
                    tools=["refund"],
                    effects=[
                        {
                            "id": "effect-1",
                            "tool": "refund",
                            "call_id": "c1",
                            "idempotency_key": "k1",
                            "fields": {"order": "o1"},
                        }
                    ],
                )
            ]
        )
        result = read(source, context("x.jsonl"))
        self.assertEqual(result.problems, ())
        effects = next(event.body for event in result.events if isinstance(event.body, EffectsRead))
        self.assertEqual(effects.tools, ("refund",))
        self.assertEqual(effects.effects[0].id, "effect-1")
        self.assertTrue(result.capabilities.has(Capability.EFFECTS))

    def test_explicit_empty_effects_are_evidence_for_the_named_tools(self) -> None:
        mapping = {key: key for key in ("kind", "tools", "effects", "clipped", "timestamp")}
        record = dict(timestamp=1, kind="effects_read", tools=["refund"])
        for paths in (None, mapping):
            with self.subTest(mapping=paths):
                ctx = context("effects", paths)
                result = read(log_line(**record, effects=[]), ctx)
                self.assertEqual(result.problems, ())
                self.assertEqual(kinds(result), ["run_started", "effects_read"])
                self.assertEqual(result.events[1].body, EffectsRead(("refund",), ()))
                self.assertTrue(result.capabilities.has(Capability.EFFECTS))
                self.assertNotIn(Capability.EFFECTS, [gap.capability for gap in result.capabilities.gaps])
                for invalid in (
                    {},
                    {"effects": None},
                    {"effects": [{}]},
                    {"effects": [{"id": "e1", "tool": "other", "fields": {}}]},
                    {"effects": [], "clipped": True},
                    {"effects": [], "tools": []},
                ):
                    damaged = read(json.dumps({**record, **invalid}), ctx)
                    self.assertNotIn("effects_read", kinds(damaged))
                    self.assertFalse(damaged.capabilities.has(Capability.EFFECTS))
                    self.assertTrue(damaged.problems)

    def test_custom_mapping_derives_supported_capabilities(self) -> None:
        mapping = {
            "type": "kind",
            "tool": "tool",
            "args": "arguments",
            "id": "call_id",
            "ts": "timestamp",
        }
        source = json.dumps(
            [{"type": "tool_call", "tool": "refund", "args": {}, "id": "c1", "ts": 1000}]
        )
        result = read(source, context("x.json", mapping))
        self.assertEqual(result.capabilities.supported, frozenset({Capability.TOOL_CALLS}))
        self.assertEqual(result.capabilities.present, frozenset({Capability.TOOL_CALLS}))
        gaps = {gap.capability: gap for gap in result.capabilities.gaps}
        self.assertEqual(gaps[Capability.RESULTS].cause, "format")
        self.assertEqual(gaps[Capability.RESULTS].status, Status.NOT_ASSESSED)
        self.assertNotIn(Capability.TOOL_CALLS, gaps)

    def test_capability_gaps_tell_format_and_run_apart(self) -> None:
        otel_result = read(otel([tool_span("s1")]), context("x.json"))
        gaps = {gap.capability: gap for gap in otel_result.capabilities.gaps}
        self.assertEqual(gaps[Capability.ERRORS].cause, "run")
        self.assertEqual(gaps[Capability.IDEMPOTENCY_KEYS].cause, "format")
        self.assertEqual(gaps[Capability.FINAL_MESSAGE].cause, "format")
        self.assertEqual(gaps[Capability.REQUESTS].cause, "format")
        self.assertEqual(gaps[Capability.EFFECTS].cause, "format")
        logs_result = read(
            log_line(
                ts=0,
                kind="tool_call",
                call_id="c1",
                tool="refund",
                arguments={},
                idempotency_key="k",
            ),
            context("x.jsonl"),
        )
        log_gaps = {gap.capability: gap for gap in logs_result.capabilities.gaps}
        self.assertEqual(log_gaps[Capability.EFFECTS].cause, "run")
        self.assertEqual(logs_result.capabilities.supported, frozenset(Capability))
        custom_result = read(
            json.dumps([{"ts": 0, "type": "model_usage", "model": "gpt", "in": 5}]),
            context(
                "x.json",
                {"ts": "timestamp", "type": "kind", "model": "model", "in": "input_tokens"},
            ),
        )
        self.assertIn(Capability.TOKENS, custom_result.capabilities.supported)
        self.assertTrue(custom_result.capabilities.has(Capability.TOKENS))
        self.assertNotIn(Capability.TOOL_CALLS, custom_result.capabilities.supported)
        self.assertEqual(custom_result.format, Format.CUSTOM)

    def test_otel_agent_span_messages_are_imported_without_a_final_guess(self) -> None:
        root = span(
            "agent-1",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "support"),
                attr("gen_ai.input.messages", json.dumps([{"role": "user", "content": "help"}])),
                attr("gen_ai.output.messages", json.dumps([{"role": "assistant", "content": "done"}])),
            ],
        )
        result = read(otel([root]), context("x.json"))
        messages = [event.body for event in result.events if isinstance(event.body, Message)]
        self.assertEqual([(m.role, m.content.value, m.final) for m in messages], [
            (Role.USER, "help", False),
            (Role.AGENT, "done", False),
        ])
        self.assertIn(
            Capability.FINAL_MESSAGE,
            {gap.capability for gap in result.capabilities.gaps if gap.cause == "format"},
        )

    def test_nested_agent_span_is_delegation_and_root_agent_is_not(self) -> None:
        root = span(
            "root",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "support"),
            ],
        )
        child = span(
            "child",
            [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("gen_ai.agent.name", "helper"),
            ],
            parent="root",
        )
        result = read(otel([root, child]), context("x.json"))
        delegations = [event.body for event in result.events if isinstance(event.body, Delegation)]
        self.assertEqual(len(delegations), 1)
        self.assertEqual(delegations[0].child_agent, "helper")
        self.assertEqual(result.problems, ())

    def test_message_final_requires_agent_role(self) -> None:
        result = read(
            log_line(ts=0, kind="message", role="user", message="hi", final=True),
            context("x.jsonl"),
        )
        self.assertIn("final_not_agent", codes(result))
        messages = [event.body for event in result.events if isinstance(event.body, Message)]
        self.assertEqual(len(messages), 1)
        self.assertFalse(messages[0].final)
        self.assertEqual(messages[0].role, Role.USER)


if __name__ == "__main__":
    unittest.main()
