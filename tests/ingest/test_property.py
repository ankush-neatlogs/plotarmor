from __future__ import annotations

import copy
import json
import random
import unittest

from plotarmor.ingest import read
from plotarmor.schema import Delegation, RunStarted, SourceRef, ToolCall, ToolResult
from tests.ingest.support import context, fixture_bytes, fixture_mapping, fixture_text, read_fixture

FORMATS = (
    ("otel_good.json", False),
    ("otel_bad.json", False),
    ("logs_good.jsonl", False),
    ("logs_bad.jsonl", False),
    ("custom_good.json", True),
    ("custom_bad.json", True),
)


def read_text(name: str, text: str, has_mapping: bool):
    mapping = fixture_mapping(name) if has_mapping else None
    return read(text, context(name, mapping))


def body_key(event) -> str:
    return json.dumps(event.body.to_dict(), sort_keys=True, ensure_ascii=False)


def event_core(event) -> dict:
    data = event.to_dict()
    data.pop("source_ref", None)
    return data


class PropertyTest(unittest.TestCase):
    def event_dicts(self, name: str):
        return [event_core(event) for event in read_fixture(name).events]

    def test_shuffling_records_gives_the_same_events(self) -> None:
        rng = random.Random(17)
        for name, has_mapping in FORMATS:
            with self.subTest(name=name):
                baseline = self.event_dicts(name)
                text = fixture_text(name)
                if name.startswith("otel_"):
                    document = json.loads(text)
                    spans = document["resourceSpans"][0]["scopeSpans"][0]["spans"]
                    rng.shuffle(spans)
                    shuffled = json.dumps(document)
                elif name.startswith("logs_"):
                    lines = text.splitlines()
                    rng.shuffle(lines)
                    shuffled = "\n".join(lines) + "\n"
                else:
                    records = json.loads(text)
                    rng.shuffle(records)
                    shuffled = json.dumps(records)
                result = read_text(name, shuffled, has_mapping)
                self.assertEqual([event_core(event) for event in result.events], baseline)
                self.assertTrue(
                    all(
                        isinstance(event.source_ref, SourceRef) and event.source_ref.source == name
                        for event in result.events
                    )
                )

    def test_duplicating_records_gives_the_same_events(self) -> None:
        for name, has_mapping in FORMATS:
            with self.subTest(name=name):
                baseline = self.event_dicts(name)
                text = fixture_text(name)
                if name.startswith("otel_"):
                    document = json.loads(text)
                    spans = document["resourceSpans"][0]["scopeSpans"][0]["spans"]
                    spans.extend(copy.deepcopy(spans))
                    duplicated = json.dumps(document)
                elif name.startswith("logs_"):
                    lines = text.splitlines()
                    duplicated = "\n".join(line for line in lines for _ in range(2)) + "\n"
                else:
                    records = json.loads(text)
                    duplicated_records = [copy.deepcopy(record) for record in records for _ in range(2)]
                    duplicated = json.dumps(duplicated_records)
                result = read_text(name, duplicated, has_mapping)
                self.assertEqual([event_core(event) for event in result.events], baseline)
                self.assertTrue(all(isinstance(event.source_ref, SourceRef) for event in result.events))
                self.assertTrue(
                    any(
                        problem.code.startswith("duplicate")
                        for problem in result.problems
                    )
                )

    def test_cut_at_every_position_never_crashes_or_invents_an_event(self) -> None:
        for name, has_mapping in FORMATS:
            with self.subTest(name=name):
                text = fixture_text(name)
                raw = fixture_bytes(name)
                baseline = read_fixture(name)
                baseline_run = baseline.events[0].body
                baseline_bodies = {
                    body_key(event)
                    for event in baseline.events
                    if not isinstance(event.body, RunStarted)
                }
                baseline_tools = {tool.name for tool in baseline_run.tools}
                baseline_requests = tuple(baseline_run.context.requests or ())
                positions = range(len(raw) + 1)
                for cut in positions:
                    result = read(raw[:cut], context(name, fixture_mapping(name) if has_mapping else None))
                    if not result.events:
                        continue
                    self.assertTrue(
                        all(
                            isinstance(event.source_ref, SourceRef)
                            and event.source_ref.source == name
                            for event in result.events
                        )
                    )
                    self.assertEqual(
                        [event.seq for event in result.events],
                        list(range(1, len(result.events) + 1)),
                    )
                    run = result.events[0].body
                    self.assertIsInstance(run, RunStarted)
                    self.assertLessEqual({tool.name for tool in run.tools}, baseline_tools)
                    self.assertLessEqual(tuple(run.context.requests or ()), baseline_requests)
                    seen_calls: set[str] = set()
                    seen_call_events: list[tuple[int, str]] = []
                    for event in result.events[1:]:
                        self.assertIn(body_key(event), baseline_bodies)
                        if isinstance(event.body, ToolCall):
                            seen_calls.add(event.body.call_id)
                            seen_call_events.append((event.seq, event.body.call_id))
                        elif isinstance(event.body, ToolResult):
                            self.assertIn(event.body.call_id, seen_calls)
                            call_seq = next(
                                seq for seq, call_id in seen_call_events if call_id == event.body.call_id
                            )
                            self.assertLess(call_seq, event.seq)
                        elif isinstance(event.body, Delegation) and event.body.call_id is not None:
                            self.assertIn(event.body.call_id, seen_calls)
                    # The text and its bytes agree at every complete cut.
                    if all(ord(char) < 128 for char in text[:cut]):
                        from_text = read(
                            raw[:cut].decode("utf-8"),
                            context(name, fixture_mapping(name) if has_mapping else None),
                        )
                        self.assertEqual(
                            [event.to_dict() for event in from_text.events],
                            [event.to_dict() for event in result.events],
                        )


if __name__ == "__main__":
    unittest.main()
