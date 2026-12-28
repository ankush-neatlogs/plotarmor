from __future__ import annotations

import hashlib
import json
import unittest

from plotarmor.ingest import Format, Status, read
from plotarmor.schema import ResultStatus, Role, RunStarted

from tests.ingest.support import (
    context,
    expected_fixture,
    fixture_bytes,
    fixture_text,
    problem_dict,
    read_fixture,
    ref_dict,
)


def _array_objects(text: str) -> list[str]:
    items: list[str] = []
    index = text.index("[") + 1
    while index < len(text):
        while index < len(text) and text[index] in " \t\r\n,":
            index += 1
        if index >= len(text) or text[index] == "]":
            break
        start = index
        depth = 0
        in_string = False
        escape = False
        while index < len(text):
            char = text[index]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
                if depth == 0:
                    index += 1
                    break
            index += 1
        items.append(text[start:index])
    return items


class FixtureTest(unittest.TestCase):
    CASES = (
        ("otel_good.json", Format.OTEL),
        ("otel_bad.json", Format.OTEL),
        ("logs_good.jsonl", Format.LOGS),
        ("logs_bad.jsonl", Format.LOGS),
        ("custom_good.json", Format.CUSTOM),
        ("custom_bad.json", Format.CUSTOM),
    )

    def assert_fixture(self, name: str, fmt: Format) -> None:
        result = read_fixture(name)
        expected = expected_fixture(name)
        self.assertEqual(result.format, fmt)
        self.assertEqual([event.to_dict() for event in result.events], expected["events"])
        self.assertEqual([ref_dict(ref) for ref in result.refs], expected["refs"])
        self.assertEqual([problem_dict(problem) for problem in result.problems], expected["problems"])
        self.assertEqual(
            sorted(cap.value for cap in result.capabilities.supported),
            expected["supported"],
        )
        self.assertEqual(
            sorted(cap.value for cap in result.capabilities.present),
            expected["present"],
        )
        self.assertEqual(
            [
                {
                    "capability": gap.capability.value,
                    "cause": gap.cause,
                    "status": gap.status.value,
                }
                for gap in result.capabilities.gaps
            ],
            expected["gaps"],
        )
        self.assertEqual(len(result.events), len(result.refs))
        self.assertTrue(all(ref.source == name for ref in result.refs))
        self.assertTrue(all(gap.status is Status.NOT_ASSESSED for gap in result.capabilities.gaps))

    def test_good_and_bad_fixture_pack(self) -> None:
        for name, fmt in self.CASES:
            with self.subTest(name=name):
                self.assert_fixture(name, fmt)

    def test_good_cases_have_no_problems(self) -> None:
        for name in ("otel_good.json", "logs_good.jsonl", "custom_good.json"):
            with self.subTest(name=name):
                result = read_fixture(name)
                self.assertEqual(result.problems, ())
                self.assertIsInstance(result.events[0].body, RunStarted)

    def test_otel_good_exposes_core_events(self) -> None:
        result = read_fixture("otel_good.json")
        bodies = [event.body for event in result.events]
        kinds = [body.kind for body in bodies]
        self.assertEqual(
            kinds,
            [
                "run_started",
                "message",
                "model_usage",
                "message",
                "tool_call",
                "tool_result",
                "delegation",
            ],
        )
        usage = next(body for body in bodies if body.kind == "model_usage")
        self.assertEqual((usage.model, usage.input_tokens, usage.output_tokens), ("gpt-synthetic", 12, 4))
        self.assertEqual(usage.chose, ("call-1",))
        call = next(body for body in bodies if body.kind == "tool_call")
        self.assertEqual((call.call_id, call.tool, call.tool_version), ("call-1", "refund", "v1"))
        self.assertEqual(call.arguments.value, {"order": "o1", "amount": 10})
        tool_result = next(body for body in bodies if body.kind == "tool_result")
        self.assertEqual(tool_result.status, ResultStatus.OK)
        self.assertEqual(tool_result.duration_ms, 200)
        self.assertEqual(tool_result.result.value, {"refund_id": "r1"})
        self.assertEqual(bodies[1].role, Role.USER)
        self.assertFalse(bodies[1].final)
        self.assertFalse(bodies[3].final)
        delegation = next(body for body in bodies if body.kind == "delegation")
        self.assertEqual(delegation.child_agent, "refund-helper")
        self.assertEqual(delegation.call_id, "call-1")

    def test_logs_good_includes_embedded_json_and_requests(self) -> None:
        result = read_fixture("logs_good.jsonl")
        bodies = [event.body for event in result.events]
        run = bodies[0]
        self.assertEqual(len(run.context.requests), 1)
        self.assertEqual(run.context.requests[0].id, "req-1")
        messages = [body for body in bodies if body.kind == "message"]
        self.assertEqual([message.content.value for message in messages], ["Refund complete", "Embedded message works"])
        self.assertTrue(messages[0].final)
        self.assertEqual(messages[0].role, Role.AGENT)
        call = next(body for body in bodies if body.kind == "tool_call")
        self.assertEqual(call.idempotency_key, "idem-1")
        self.assertEqual(call.model_call_id, "mcall-1")

    def test_custom_good_uses_mapping_for_all_mapped_fields(self) -> None:
        result = read_fixture("custom_good.json")
        bodies = [event.body for event in result.events]
        call = next(body for body in bodies if body.kind == "tool_call")
        self.assertEqual(call.arguments.value, {"order": "o10"})
        self.assertEqual(call.idempotency_key, "ik-1")
        self.assertEqual(call.model_call_id, "m1")
        usage = next(body for body in bodies if body.kind == "model_usage")
        self.assertEqual((usage.input_tokens, usage.output_tokens, usage.chose), (7, 2, ("m1",)))
        self.assertEqual(bodies[0].context.requests[0].id, "req-c")

    def test_raw_ref_hashes_match_original_parts(self) -> None:
        logs = fixture_text("logs_good.jsonl").splitlines()
        result = read_fixture("logs_good.jsonl")
        for ref in result.refs:
            if ref.position.path.startswith("line["):
                number = int(ref.position.path.removeprefix("line[").removesuffix("]"))
                self.assertEqual(ref.sha256, hashlib.sha256(logs[number - 1].encode()).hexdigest())

        custom_text = fixture_text("custom_good.json")
        custom = json.loads(custom_text)
        raw_items = _array_objects(custom_text)
        self.assertEqual([json.loads(item) for item in raw_items], custom)
        result = read_fixture("custom_good.json")
        order = [1, 0, 2, 3]
        for ref, index in zip(result.refs[1:], order):
            self.assertEqual(ref.sha256, hashlib.sha256(raw_items[index].encode()).hexdigest())

        otel_text = fixture_text("otel_good.json")
        otel = json.loads(otel_text)
        spans = otel["resourceSpans"][0]["scopeSpans"][0]["spans"]
        raw_spans = []
        for span in spans:
            marker = '"spanId": "' + span["spanId"] + '"'
            position = otel_text.index(marker)
            open_brace = otel_text.rfind("{", 0, position)
            depth = 0
            in_string = False
            escape = False
            index = open_brace
            while index < len(otel_text):
                char = otel_text[index]
                if in_string:
                    if escape:
                        escape = False
                    elif char == "\\":
                        escape = True
                    elif char == '"':
                        in_string = False
                elif char == '"':
                    in_string = True
                elif char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth == 0:
                        break
                index += 1
            raw_span = otel_text[open_brace : index + 1]
            self.assertEqual(json.loads(raw_span), span)
            raw_spans.append(raw_span)
        result = read_fixture("otel_good.json")
        for ref in result.refs:
            if ".spans[" in ref.position.path:
                number = int(ref.position.path.split(".spans[", 1)[1].split("]", 1)[0])
                self.assertEqual(ref.sha256, hashlib.sha256(raw_spans[number].encode()).hexdigest())

    def test_lines_input_is_accepted(self) -> None:
        source = fixture_text("logs_good.jsonl")
        from_bytes = read(fixture_bytes("logs_good.jsonl"), context("logs_good.jsonl"))
        from_lines = read(source.splitlines(), context("logs_good.jsonl"))
        self.assertEqual(
            [event.to_dict() for event in from_bytes.events],
            [event.to_dict() for event in from_lines.events],
        )
        self.assertEqual([ref.position for ref in from_bytes.refs], [ref.position for ref in from_lines.refs])


if __name__ == "__main__":
    unittest.main()
