"""The `responses` style against a server in the test that streams badly. No real model."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import traceback
import unittest
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.models import (
    HttpModel,
    ModelError,
    ModelResponse,
    ModelSettings,
    RecordingClient,
    ReplayClient,
    TokenUsage,
    ToolCall,
)
from plotarmor.reference import SupportAgent
from plotarmor.reference.shop import REQUEST, Shop, careless_model

KEY = "synthetic-key-0123456789"
TOOL = {"name": "look_up", "description": "Look up", "input_schema": {"type": "object", "properties": {"id": {}}}}
USAGE = {
    "input_tokens": 90,
    "input_tokens_details": {"cached_tokens": 30},
    "output_tokens": 40,
    "output_tokens_details": {"reasoning_tokens": 25},
    "total_tokens": 130,
}
THOUGHT = {
    "type": "reasoning",
    "id": "rs_1",
    "summary": [{"type": "summary_text", "text": "readable thoughts"}],
    "content": [{"type": "reasoning_text", "text": "raw thoughts"}],
    "encrypted_content": "c2VjcmV0",
    "status": "completed",
}


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def message(text: str, kind: str = "output_text", **more: Any) -> dict[str, Any]:
    part = {"type": kind, "refusal" if kind == "refusal" else "text": text}
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [part], **more}


def call(call_id: str, arguments: str, name: str = "look_up") -> dict[str, Any]:
    return {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "name": name, "arguments": arguments, "status": "completed"}


def events(*items: dict[str, Any], end: str = "completed", listed: bool = False, **response: Any) -> list[dict[str, Any]]:
    """What the API sends for these items. `listed` repeats them in the last event."""
    out: list[dict[str, Any]] = [{"type": "response.created", "response": {"status": "in_progress", "output": []}}]
    for index, item in enumerate(items):
        out.append({"type": "response.output_item.added", "output_index": index, "item": {**item, "status": "in_progress"}})
        if item["type"] == "message":
            text = item["content"][0].get("text")
            out.append({"type": "response.output_text.delta", "output_index": index, "delta": text})
        if item["type"] == "function_call":
            out.append({"type": "response.function_call_arguments.delta", "output_index": index, "delta": item["arguments"]})
        out.append({"type": "response.output_item.done", "output_index": index, "item": item})
    last = {"model": "m-1", "status": end, "output": list(items) if listed else [], "usage": USAGE, **response}
    return [*out, {"type": f"response.{end}", "response": last}]


def wire(sent: Iterable[dict[str, Any]], newline: str = "\n") -> bytes:
    lines = (f"event: {e.get('type')}{newline}data: {json.dumps(e, ensure_ascii=False)}{newline}{newline}" for e in sent)
    return "".join(lines).encode()


Send = Callable[["Handler"], None]


class Provider(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.answer: Callable[[Any], Send] = lambda body: lambda handler: None
        self.answers: list[Send] = []
        self.seen: list[tuple[str, dict[str, str], Any]] = []
        self.release = threading.Event()


class Handler(BaseHTTPRequestHandler):
    server: Provider

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        (self.server.answers.pop(0) if self.server.answers else self.server.answer(body))(self)

    def begin(self, status: int = 200, **headers: str) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


def stream(*pieces: bytes) -> Send:
    def send(handler: Handler) -> None:
        handler.begin(Content_Type="text/event-stream")
        for piece in pieces:
            handler.wfile.write(piece)

    return send


def refuse(status: int, message: str = "no", **headers: str) -> Send:
    def send(handler: Handler) -> None:
        handler.begin(status, **headers)
        handler.wfile.write(json.dumps({"error": {"message": message}}).encode())

    return send


class ResponsesTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "run.json"
        self.provider = Provider()
        thread = threading.Thread(target=self.provider.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        self.addCleanup(self.provider.release.set)
        for patch in (mock.patch.dict(os.environ, {"TEST_KEY": KEY}), mock.patch("plotarmor.models.http.time.sleep")):
            self.slept = patch.start()
            self.addCleanup(patch.stop)

    def model(self, **settings: Any) -> HttpModel:
        url = f"http://127.0.0.1:{self.provider.server_port}/v1"
        return HttpModel(ModelSettings("responses", "m", **{"base_url": url, "key_env": "TEST_KEY", "retries": 0, **settings}))

    def ask(self, *answers: Send, **settings: Any) -> ModelResponse:
        self.provider.answers[:] = answers
        return self.model(**settings).complete([user("Hi")], [TOOL])

    def failure(self, *answers: Send, **settings: Any) -> ModelError:
        with self.assertRaises(ModelError) as caught:
            self.ask(*answers, **settings)
        self.assertNotIn(KEY, "".join(traceback.format_exception(caught.exception)))
        return caught.exception

    def test_the_request(self) -> None:
        self.provider.answers[:] = [stream(wire(events(message("ok"))))]
        self.model(options={"reasoning": {"effort": "low"}}).complete(
            [
                {"role": "system", "content": "Be kind."},
                user("Hi"),
                ModelResponse("Looking.", (ToolCall("a", "look_up", {"id": 1}), ToolCall("b", "look_up", "{broken"))).message(),
                {"role": "tool", "tool_call_id": "a", "name": "look_up", "content": "one", "is_error": False},
                {"role": "tool", "tool_call_id": "b", "name": "look_up", "content": "Error: bad", "is_error": True},
            ],
            [TOOL],
        )
        path, headers, body = self.provider.seen[0]
        self.assertEqual((path, headers["authorization"]), ("/v1/responses", f"Bearer {KEY}"))
        self.assertEqual(
            body,
            {
                "model": "m",
                "instructions": "Be kind.",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]},
                    {"type": "message", "role": "assistant", "content": "Looking."},
                    {"type": "function_call", "call_id": "a", "name": "look_up", "arguments": '{"id": 1}'},
                    {"type": "function_call", "call_id": "b", "name": "look_up", "arguments": "{broken"},
                    {"type": "function_call_output", "call_id": "a", "output": "one"},
                    {"type": "function_call_output", "call_id": "b", "output": "Error: bad"},
                ],
                "tools": [
                    {"type": "function", "name": "look_up", "description": "Look up", "parameters": TOOL["input_schema"], "strict": False}
                ],
                "stream": True,
                "store": False,
                "include": ["reasoning.encrypted_content"],
                "reasoning": {"effort": "low"},
            },
        )

    def test_a_key_split_across_output_parts_sets_the_stop_flag(self) -> None:
        item = message("")
        item["content"] = [
            {"type": "output_text", "text": KEY[: len(KEY) // 2]},
            {"type": "output_text", "text": KEY[len(KEY) // 2 :]},
        ]
        self.provider.answers[:] = [stream(wire(events(item)))]
        model = self.model()
        response = model.complete([user("Hi")])
        self.assertEqual(response.text, "[redacted]")
        self.assertTrue(model.key_came_back)

    def test_reasoning_goes_back_with_its_calls_and_no_more_of_it_than_needed(self) -> None:
        items = [THOUGHT, message("Let me see.", phase="commentary"), call("a", '{"id": 1}'), call("b", '{"id": ')]
        response = self.ask(stream(wire(events(*items))))
        self.assertEqual((response.text, response.finish_reason, response.model_id), ("Let me see.", "tool_calls", "m-1"))
        self.assertEqual(response.tool_calls, (ToolCall("a", "look_up", {"id": 1}), ToolCall("b", "look_up", '{"id": ')))
        self.assertEqual(response.usage, TokenUsage(90, 40, 30, 25))

        results = [{"role": "tool", "tool_call_id": i, "name": "look_up", "content": i, "is_error": False} for i in "ab"]
        self.provider.answers[:] = [stream(wire(events(message("Done."))))]
        recorder = RecordingClient(self.model(), self.path)
        recorder.complete([user("Hi"), response.message(), *results])
        self.assertEqual(
            self.provider.seen[1][2]["input"][1:],
            [
                {"type": "reasoning", "id": "rs_1", "encrypted_content": "c2VjcmV0", "summary": []},
                {"type": "message", "role": "assistant", "content": "Let me see.", "phase": "commentary"},
                {"type": "function_call", "call_id": "a", "name": "look_up", "arguments": '{"id": 1}'},
                {"type": "function_call", "call_id": "b", "name": "look_up", "arguments": '{"id": '},
                {"type": "function_call_output", "call_id": "a", "output": "a"},
                {"type": "function_call_output", "call_id": "b", "output": "b"},
            ],
        )
        self.assertNotIn("thoughts", self.path.read_text())

    def test_any_way_of_cutting_the_bytes_gives_the_same_answer(self) -> None:
        items = [THOUGHT, message("Zurück: 5 € ✓ 👍"), call("a", '{"id": "é"}')]
        whole = wire(events(*items))
        middle = whole.index("👍".encode()) + 2
        noisy = b": hello\n\n" + whole.replace(b"\n\n", b"\n\n: keep-alive\n\nretry: 5\n\n") + b"data: [DONE]\n\n"
        cases: dict[str, Send] = {
            "all at once": stream(whole),
            "in the middle of a character": stream(whole[:middle], whole[middle:]),
            "one byte at a time": stream(*(whole[i : i + 1] for i in range(len(whole)))),
            "comments and keep-alives": stream(noisy),
            "other line ends": stream(wire(events(*items), "\r\n")),
            "data on several lines": stream(whole.replace(b'data: {"type"', b'data: {\ndata: "type"')),
            "items also in the last event": stream(wire(events(*items, listed=True))),
            "items only in the last event": stream(wire(events(*items, listed=True)[-1:])),
        }
        for name, send in cases.items():
            with self.subTest(name):
                response = self.ask(send)
                self.assertEqual(response.text, "Zurück: 5 € ✓ 👍")
                self.assertEqual(response.tool_calls, (ToolCall("a", "look_up", {"id": "é"}),))

    def test_a_stream_cut_anywhere_is_a_failure_and_never_half_an_answer(self) -> None:
        whole = wire(events(THOUGHT, message("Hello there"), call("a", '{"id": 1}')))
        ends = {i + 2 for i in range(len(whole)) if whole[i : i + 2] == b"\n\n"} - {len(whole)}
        for cut in sorted({0, len(whole) - 1, *ends, *range(1, len(whole), 97)}):
            with self.subTest(cut=cut):
                self.assertEqual(self.failure(stream(whole[:cut])).kind, "provider_failed")

        def chunked(handler: Handler) -> None:
            handler.begin(Transfer_Encoding="chunked")
            handler.wfile.write(b"%x\r\n" % len(whole) + whole[:-40])

        self.assertEqual(self.failure(chunked).kind, "provider_failed")
        # What a server may still send after it broke off.
        for rest in (b"data: [DONE]\n\n", b"\n\ndata: [DONE]\n\n", b'event: error\ndata: {"type": "error"}\n\n'):
            for place in (len(whole) - 40, sorted(ends)[-1]):
                self.assertEqual(self.failure(stream(whole[:place], rest)).kind, "provider_failed")

    def test_an_end_that_leaves_a_call_out_is_a_failure(self) -> None:
        sent = events(message("Refunding."), call("a", "{}"))
        without = [e for e in sent if not (e["type"] == "response.output_item.done" and e["output_index"] == 1)]
        self.assertIn("a part of it missing", str(self.failure(stream(wire(without)))))
        half = {**call("a", '{"id": 1'), "status": "incomplete"}
        self.assertEqual(self.failure(stream(wire(events(half)))).kind, "provider_failed")

    def test_errors_in_the_stream(self) -> None:
        begun = events(message("Hello"))[:-1]
        cases: list[tuple[dict[str, Any], str, str, int]] = [
            ({"type": "error", "code": "server_error", "message": f"broke {KEY}"}, "provider_failed", r"\(server_error\) broke \[redacted\]", 2),
            ({"type": "error", "error": {"code": None, "message": "nested"}}, "provider_failed", "nested", 2),
            ({"error": {"message": "bare"}}, "provider_failed", "bare", 2),
            ({"type": "response.failed", "response": {"error": {"code": "rate_limit_exceeded", "message": "slow"}}}, "rate_limit", "slow", 2),
            ({"type": "response.failed", "response": {"error": {"code": "invalid_prompt", "message": "bad"}}}, "provider_failed", "bad", 1),
            ({"type": "response.failed", "response": {"error": None}}, "provider_failed", "failed during its answer", 2),
            ({"type": "response.failed"}, "provider_failed", "failed during its answer", 2),
            ({"type": "response.completed"}, "bad_response", "form of the responses API", 1),
        ]
        for event, kind, said, attempts in cases:
            with self.subTest(event):
                self.provider.seen.clear()
                error = self.failure(*[stream(wire([*begun, event]))] * 2, retries=1)
                self.assertEqual((error.kind, len(self.provider.seen)), (kind, attempts))
                self.assertRegex(str(error), said)

    def test_statuses(self) -> None:
        for status, kind in ((502, "provider_failed"), (503, "provider_failed"), (429, "rate_limit"), (400, "http"), (401, "auth")):
            with self.subTest(status):
                error = self.failure(refuse(status, f"about {KEY}"))
                self.assertEqual((error.kind, error.status), (kind, status))

    def test_it_tries_again_and_says_how_often_it_failed(self) -> None:
        whole = wire(events(message("Hi"), call("a", "{}")))
        response = self.ask(refuse(502), stream(whole[:-30]), stream(whole), retries=2)
        self.assertEqual((response.text, response.failed_attempts, len(response.tool_calls)), ("Hi", 2, 1))
        self.assertEqual(self.ask(stream(whole)).failed_attempts, 0)

    def test_silence_and_a_long_answer_are_two_limits(self) -> None:
        def silent(handler: Handler) -> None:
            handler.begin()
            handler.wfile.write(b": hello\n\n")
            self.provider.release.wait(10)

        def endless(handler: Handler) -> None:
            handler.begin()
            try:
                while not self.provider.release.wait(0.01):
                    handler.wfile.write(b": keep-alive\n\n")
            except OSError:
                pass  # the client has gone, as it should

        error = self.failure(silent, timeout_s=0.1)
        self.assertEqual((error.kind, "sent nothing for 0.1 seconds" in str(error)), ("timeout", True))
        error = self.failure(endless, timeout_s=5, total_s=0.1)
        self.assertEqual((error.kind, "took more than 0.1 seconds" in str(error)), ("timeout", True))

    def test_an_incomplete_answer_says_why_and_calls_nothing(self) -> None:
        for why, reason in (("max_output_tokens", "length"), ("content_filter", "refusal")):
            with self.subTest(why):
                sent = events(message("So far"), call("a", "{}"), end="incomplete", incomplete_details={"reason": why})
                response = self.ask(stream(wire(sent)))
                self.assertEqual((response.text, response.finish_reason, response.tool_calls), ("So far", reason, ()))

        for details in ({"reason": "steered"}, None):
            error = self.failure(stream(wire(events(message("So far"), end="incomplete", incomplete_details=details))))
            self.assertEqual((error.kind, "stopped its answer early" in str(error)), ("provider_failed", True))

    def test_a_refusal(self) -> None:
        response = self.ask(stream(wire(events(message("I cannot help.", "refusal")))))
        self.assertEqual((response.text, response.finish_reason), ("I cannot help.", "refusal"))

    def test_a_refusal_stays_in_the_history_in_its_place(self) -> None:
        both = message("I looked.")
        both["content"].append({"type": "refusal", "refusal": "I cannot help."})
        response = self.ask(stream(wire(events(THOUGHT, both))))
        self.assertEqual((response.text, response.finish_reason), ("I cannot help.", "refusal"))
        self.provider.answers[:] = [stream(wire(events(message("ok"))))]
        self.model().complete([user("Hi"), response.message(), user("Why?")])
        self.assertEqual(
            self.provider.seen[-1][2]["input"][1:-1],
            [
                {"type": "reasoning", "id": "rs_1", "encrypted_content": "c2VjcmV0", "summary": []},
                {
                    "type": "message",
                    "id": "msg_1",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {"type": "output_text", "text": "I looked.", "annotations": []},
                        {"type": "refusal", "refusal": "I cannot help."},
                    ],
                },
            ],
        )

    def test_an_endless_line_and_an_endless_answer_are_refused(self) -> None:
        for limit, size in (("MAX_LINE", 100), ("MAX_ANSWER", 1000)):
            with self.subTest(limit), mock.patch(f"plotarmor.models.responses.{limit}", size):
                sent = b"data: " + b"x" * 200 if limit == "MAX_LINE" else b": keep-alive\n\n" * 100
                error = self.failure(stream(sent))
                self.assertEqual((error.kind, "far too long" in str(error)), ("bad_response", True))

    def test_unknown_usage_is_none(self) -> None:
        for usage in (None, {}, {"input_tokens": "9", "output_tokens": -1, "input_tokens_details": None}):
            with self.subTest(usage):
                self.assertEqual(self.ask(stream(wire(events(message("Hi"), usage=usage)))).usage, TokenUsage())

    def test_it_says_that_an_output_limit_may_not_be_kept(self) -> None:
        self.assertFalse(self.model().limits_output)
        self.assertIs(self.model().about["limits_output"], False)
        self.assertTrue(self.model(limits_output=True).limits_output)
        self.assertTrue(HttpModel(ModelSettings("openai", "m")).limits_output)
        with self.assertRaisesRegex(ValueError, "max_output_tokens"):
            self.model(options={"max_tokens": 5})

    def test_a_proxy_is_not_used_on_this_machine(self) -> None:
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}):
            self.assertEqual(self.ask(stream(wire(events(message("direct"))))).text, "direct")

    def test_the_agent_refunds_twice_and_the_recording_replays_it(self) -> None:
        def answer(body: Any) -> Send:
            # Play the careless model from what the API was sent.
            names = {i["call_id"]: i["name"] for i in body["input"] if i["type"] == "function_call"}
            talk = [
                {"role": "tool", "name": names[i["call_id"]], "content": i["output"], "is_error": i["output"].startswith("Error")}
                if i["type"] == "function_call_output"
                else {"role": "other"}
                for i in body["input"]
            ]
            turn = careless_model(talk, [])
            wanted = [call(c.id, json.dumps(c.arguments), c.name) for c in turn.tool_calls]
            thought = {**THOUGHT, "id": f"rs_{len(talk)}"}
            return stream(wire(events(thought, *wanted, *([message(turn.text)] if turn.text else []))))

        self.provider.answer = answer
        shop = Shop(timeouts=1)
        live = SupportAgent(RecordingClient(self.model(), self.path), shop.tools()).run(REQUEST)
        self.assertEqual((live.stopped, live.text, len(live.turns)), ("answered", "Done. I refunded order-100 in full.", 4))
        self.assertEqual(len(shop.refunds), 2)
        thoughts = [i["id"] for i in self.provider.seen[-1][2]["input"] if i["type"] == "reasoning"]
        self.assertEqual(len(thoughts), 3)

        self.assertNotIn(KEY, self.path.read_text())
        again = Shop(timeouts=1)
        with mock.patch.dict(os.environ, {"TEST_KEY": ""}):
            replay = ReplayClient(self.path)
            self.assertEqual(SupportAgent(replay, again.tools()).run(REQUEST), live)
        replay.check_finished()
        self.assertEqual((again.refunds, len(self.provider.seen)), (shop.refunds, 4))


if __name__ == "__main__":
    unittest.main()
