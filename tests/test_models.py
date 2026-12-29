"""The model clients: live ones against a server in the test, recording and replay. No real model."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import tempfile
import threading
import traceback
import unittest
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
    RecordingMismatch,
    ReplayClient,
    ScriptedClient,
    TokenUsage,
    ToolCall,
)
from plotarmor.models.__main__ import main as accept_main

KEY = "synthetic-key-0123456789"
TOOL = {"name": "look_up", "description": "Look up", "input_schema": {"type": "object", "properties": {}}}


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


CONVERSATION = [
    {"role": "system", "content": "Be kind."},
    user("Hi"),
    ModelResponse("Looking.", (ToolCall("a", "look_up", {"id": 1}), ToolCall("b", "look_up", "{broken"))).message(),
    {"role": "tool", "tool_call_id": "a", "name": "look_up", "content": "one", "is_error": False},
    {"role": "tool", "tool_call_id": "b", "name": "look_up", "content": "Error: bad", "is_error": True},
]


class Provider(ThreadingHTTPServer):
    """Gives the planned answers in order, each (status, body, headers), and keeps the requests."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.answers: list[tuple[int, Any, dict[str, str]]] = []
        self.seen: list[tuple[str, dict[str, str], Any]] = []
        self.release = threading.Event()  # a "hang" waits for it


class Handler(BaseHTTPRequestHandler):
    server: Provider

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        status, answer, headers = self.server.answers.pop(0)
        if answer == "hang":
            self.server.release.wait(10)
            return
        if answer == "drop":
            return
        if isinstance(answer, tuple):  # these bytes as they are, and then one byte at a time for ever
            try:
                self.wfile.write(answer[0])
                while not self.server.release.wait(0.02):
                    self.wfile.write(b"x")
            except OSError:
                pass  # the client has gone, as it should
            return
        if isinstance(answer, bytes):  # as it is, with nothing that tells its length
            self.wfile.write(answer)
            return
        data = answer.encode() if isinstance(answer, str) else json.dumps(answer).encode()
        self.send_response(status)
        for name, value in {"Content-Length": str(len(data)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_CONNECT(self) -> None:
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        self.send_error(502)

    def log_message(self, *args: Any) -> None:
        pass


def openai_answer(message: dict[str, Any], reason: str = "stop", **more: Any) -> dict[str, Any]:
    return {"model": "m-1", "choices": [{"message": message, "finish_reason": reason}], **more}


class HttpModelTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.provider = Provider()
        thread = threading.Thread(target=self.provider.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        self.addCleanup(self.provider.release.set)
        patches = [mock.patch.dict(os.environ, {"TEST_KEY": KEY}), mock.patch("plotarmor.models.http.time.sleep")]
        _, self.sleep = (patch.start() for patch in patches)
        for patch in patches:
            self.addCleanup(patch.stop)

    def model(self, api: str = "openai", **settings: Any) -> HttpModel:
        url = f"http://127.0.0.1:{self.provider.server_port}/v1"
        return HttpModel(ModelSettings(api, "m", **{"base_url": url, "key_env": "TEST_KEY", **settings}))  # type: ignore[arg-type]

    def answer(self, body: Any, status: int = 200, **headers: str) -> None:
        self.provider.answers.append((status, body, {k.replace("_", "-"): v for k, v in headers.items()}))

    def failure(self, model: HttpModel) -> ModelError:
        with self.assertRaises(ModelError) as caught:
            model.complete([user("Hi")])
        self.assertNotIn(KEY, "".join(traceback.format_exception(caught.exception)))
        return caught.exception

    def test_openai_request_and_answer(self) -> None:
        call = {"id": "c", "type": "function", "function": {"name": "look_up", "arguments": '{"id": 2}'}}
        broken = {"type": "function", "function": {"name": "look_up", "arguments": '{"id": '}}
        usage = {"prompt_tokens": 9, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 3}}
        self.answer(openai_answer({"content": None, "tool_calls": [call, broken]}, "tool_calls", usage=usage))
        response = self.model(options={"max_tokens": 50}).complete(CONVERSATION, [TOOL])

        self.assertEqual(
            response,
            ModelResponse(
                None,
                (ToolCall("c", "look_up", {"id": 2}), ToolCall("call_5_1", "look_up", '{"id": ')),
                TokenUsage(9, 4, 3),
                "m-1",
                "tool_calls",
            ),
        )
        path, headers, body = self.provider.seen[0]
        self.assertEqual((path, headers["authorization"]), ("/v1/chat/completions", f"Bearer {KEY}"))
        self.assertEqual((body["model"], body["max_tokens"]), ("m", 50))
        self.assertEqual(body["tools"][0]["function"]["parameters"], TOOL["input_schema"])
        sent = body["messages"][2]["tool_calls"]
        self.assertEqual([c["function"]["arguments"] for c in sent], ['{"id": 1}', "{broken"])
        self.assertEqual({c["type"] for c in sent}, {"function"})
        self.assertEqual(body["messages"][4], {"role": "tool", "tool_call_id": "b", "content": "Error: bad"})

    def test_anthropic_request_and_answer(self) -> None:
        content = [
            {"type": "thinking", "thinking": "hm", "signature": "s"},
            {"type": "text", "text": "Let me see."},
            {"type": "tool_use", "id": "c", "name": "look_up", "input": {"id": 2}},
        ]
        usage = {"input_tokens": 5, "output_tokens": 4, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 1}
        self.answer({"model": "m-1", "content": content, "stop_reason": "tool_use", "usage": usage})
        self.answer({"model": "m-1", "content": [{"type": "text", "text": "Hi"}], "stop_reason": "end_turn"})
        model = self.model("anthropic")
        response = model.complete(CONVERSATION, [TOOL])

        self.assertEqual((response.text, response.finish_reason), ("Let me see.", "tool_calls"))
        self.assertEqual(response.tool_calls, (ToolCall("c", "look_up", {"id": 2}),))
        self.assertEqual(response.usage, TokenUsage(9, 4, 3))
        path, headers, body = self.provider.seen[0]
        self.assertEqual((path, headers["x-api-key"]), ("/v1/messages", KEY))
        self.assertNotIn("authorization", headers)
        self.assertEqual((body["system"], body["tools"]), ("Be kind.", [TOOL]))
        self.assertEqual([m["role"] for m in body["messages"]], ["user", "assistant", "user"])
        self.assertEqual(body["messages"][1]["content"][2]["input"], {"malformed": "{broken"})
        self.assertEqual([b["is_error"] for b in body["messages"][2]["content"]], [False, True])

        # The next request gives the signed thinking back unchanged.
        result = {"role": "tool", "tool_call_id": "c", "name": "look_up", "content": "two", "is_error": False}
        last = model.complete([user("Hi"), response.message(), result])
        self.assertEqual(self.provider.seen[1][2]["messages"][1], {"role": "assistant", "content": content})
        self.assertEqual((last.finish_reason, last.usage), ("stop", TokenUsage(None, None, None)))

    def test_unknown_usage_is_none(self) -> None:
        for usage in ({}, {"usage": None}, {"usage": {"prompt_tokens": None, "completion_tokens": "4"}}):
            with self.subTest(usage):
                self.answer(openai_answer({"content": "Hi"}, **usage))
                self.assertEqual(self.model().complete([user("Hi")]).usage, TokenUsage(None, None, None))

    def test_a_refusal_has_its_own_finish_reason(self) -> None:
        self.answer(openai_answer({"content": None, "refusal": "I cannot help."}))
        response = self.model().complete([user("Hi")])
        self.assertEqual((response.text, response.finish_reason), ("I cannot help.", "refusal"))

    def test_it_tries_again_and_waits_as_long_as_asked(self) -> None:
        self.answer({"error": {"message": "slow down"}}, 429, Retry_After="7")
        self.answer("drop")
        self.answer(openai_answer({"content": "Hi"}))
        self.assertEqual(self.model().complete([user("Hi")]).text, "Hi")
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [7.0, 1.0])

    def test_an_error_or_nothing_in_an_answer_with_status_200_is_a_failure_of_the_provider(self) -> None:
        # A server that stands for several providers answers 200 and puts the provider's failure in the body.
        self.answer({"error": {"code": 502, "message": f"upstream down {KEY}"}})
        self.answer(openai_answer({"content": None}))  # a provider that is starting up answers with nothing
        self.answer({"choices": [{"message": {"content": "partial"}, "finish_reason": "error", "error": {"code": 503, "message": "cut"}}]})
        self.answer(openai_answer({"content": "Hi"}))
        response = self.model(retries=3).complete([user("Hi")])
        self.assertEqual((response.text, response.failed_attempts, len(self.provider.seen)), ("Hi", 3, 4))
        self.provider.seen.clear()
        self.answer({"error": {"code": 400, "message": f"bad request {KEY}"}})
        error = self.failure(self.model())
        self.assertEqual((error.kind, error.status, len(self.provider.seen)), ("provider_failed", 400, 1))
        self.assertIn("bad request [redacted]", str(error))
        for _ in range(3):
            self.answer(openai_answer({"content": ""}))
        self.assertEqual(self.failure(self.model()).kind, "provider_failed")
        # An answer that the output limit cut to nothing is the model's, and trying again does not help.
        self.answer(openai_answer({"content": None}, "length"))
        self.assertEqual(self.model().complete([user("Hi")]).finish_reason, "length")

    def test_the_cost_the_provider_and_the_reasoning_of_an_answer_are_kept(self) -> None:
        details = [{"type": "reasoning.text", "text": "The customer wants a refund.", "id": "r-1", "index": 0}]
        call = {"id": "c1", "type": "function", "function": {"name": "act", "arguments": "{}"}}
        usage = {"prompt_tokens": 100, "completion_tokens": 40, "completion_tokens_details": {"reasoning_tokens": 25}, "cost": 0.0000391}
        self.answer(openai_answer({"content": None, "reasoning": "The customer wants a refund.", "reasoning_details": details, "tool_calls": [call]}, "tool_calls", usage=usage, provider="DeepSeek"))
        self.answer(openai_answer({"content": "Done."}))
        model = self.model(options={"provider": {"order": ["DeepSeek"], "allow_fallbacks": False}})
        first = model.complete([user("Hi")])
        self.assertEqual((first.provider, first.usage.cost_microusd, first.usage.reasoning_tokens, first.usage.output_tokens), ("DeepSeek", 40, 25, 40))
        model.complete([user("Hi"), first.message(), {"role": "tool", "tool_call_id": "c1", "name": "act", "content": "ok", "is_error": False}])
        sent = [body for _, _, body in self.provider.seen]
        self.assertEqual(sent[0]["provider"], {"order": ["DeepSeek"], "allow_fallbacks": False})
        # The reasoning goes back as it came, before the results of the calls.
        self.assertEqual(sent[1]["messages"][1]["reasoning_details"], details)
        self.assertNotIn("reasoning", sent[1]["messages"][1])
        self.assertNotIn("temperature", sent[0])

    def test_it_gives_up_after_the_retries(self) -> None:
        for _ in range(3):
            self.answer({"error": {"message": f"overloaded {KEY}"}}, 503)
        error = self.failure(self.model())
        self.assertEqual((error.kind, error.status, len(self.provider.seen)), ("provider_failed", 503, 3))
        self.assertIn("overloaded [redacted]", str(error))

    def test_a_timeout_says_so(self) -> None:
        self.answer("hang")
        error = self.failure(self.model(timeout_s=0.05, retries=0))
        self.assertEqual(error.kind, "timeout")

    def test_a_server_that_never_stops_sending_is_left_at_the_time_limit(self) -> None:
        # Far less than the silence that would end it, so only the total can.
        places = {
            "the status": b"HTTP/1.0 200 ",
            "a header": b"HTTP/1.0 200 OK\r\nX-Long: ",
            "the answer": b"HTTP/1.0 200 OK\r\n\r\n",
            "an error": b"HTTP/1.0 500 Oops\r\n\r\n",
        }
        for api in ("openai", "responses", "anthropic"):
            for place, start in places.items():
                with self.subTest(api, place=place):
                    self.answer((start,))
                    error = self.failure(self.model(api, timeout_s=30, total_s=0.2, retries=0))
                    self.assertEqual((error.kind, "more than 0.2 seconds" in str(error)), ("timeout", True))

    def test_half_an_answer_is_a_failure_of_the_provider_and_nonsense_is_not(self) -> None:
        whole = json.dumps(openai_answer({"content": 'a "quoted" } é ✓'}), ensure_ascii=False).encode()
        head = b"HTTP/1.0 200 OK\r\n\r\n"
        for api in ("openai", "anthropic"):
            for cut in range(len(whole)):
                self.answer(head + whole[:cut])
                self.assertEqual(self.failure(self.model(api, retries=0)).kind, "provider_failed", whole[:cut])
            framed = [
                b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n" % len(whole) + whole[:20],
                b"HTTP/1.0 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n" % len(whole) + whole[:20],
                b"HTTP/1.0 200 OK\r\nContent-Length: 20\r\n\r\n" + whole[:20],
            ]
            for body in framed:
                self.answer(body)
                self.assertEqual(self.failure(self.model(api, retries=0)).kind, "provider_failed", body)
            for nonsense in (b"<html>{", b"{oops}", b'{"a": 1}}', b"[]", b"{}"):
                self.answer(head + nonsense)
                self.assertEqual(self.failure(self.model(api, retries=0)).kind, "bad_response", nonsense)
        self.answer(head + whole)
        self.assertEqual(self.model().complete([user("Hi")]).text, 'a "quoted" } é ✓')
        with mock.patch("plotarmor.models.http.MAX_ANSWER", 10):
            self.answer(head + whole)
            self.assertIn("far too long", str(self.failure(self.model())))

    def test_errors_that_no_retry_can_help(self) -> None:
        elsewhere = f"http://127.0.0.1:{self.provider.server_port}/elsewhere"
        cases: list[tuple[str, int, Any, dict[str, str]]] = [
            ("http", 400, {"error": {"message": "bad tool"}}, {}),
            ("auth", 401, {"error": {"message": "wrong key synth***6789"}}, {}),
            ("http", 302, "", {"Location": elsewhere}),  # a redirect must not take the key along
            ("bad_response", 200, "<html>", {}),
            ("bad_response", 200, {"choices": []}, {}),
            ("bad_response", 200, [], {}),
        ]
        for kind, status, body, headers in cases:
            with self.subTest(kind, status=status, body=body):
                self.provider.seen.clear()
                self.answer(body, status, **headers)
                error = self.failure(self.model())
                self.assertEqual((error.kind, len(self.provider.seen)), (kind, 1))
                self.assertNotIn("6789", str(error))

    def test_the_key_comes_only_from_the_environment(self) -> None:
        for value in ("", KEY + "\nX-Other: 1"):
            with self.subTest(value), mock.patch.dict(os.environ, {"TEST_KEY": value}):
                error = self.failure(self.model())
                self.assertEqual(error.kind, "no_key")
                self.assertIn("TEST_KEY", str(error))
        self.assertEqual(self.provider.seen, [])

    def test_a_recording_never_holds_the_key(self) -> None:
        self.answer(openai_answer({"content": f"You sent {KEY}"}))
        self.answer({"error": f"no {KEY}"}, 400)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "run.json"
            recorder = RecordingClient(self.model(), path)
            recorder.complete([user("Hi")])
            with self.assertRaises(ModelError):
                recorder.complete([user("Hi")])
            text = path.read_text()
        self.assertEqual(self.provider.seen[0][1]["authorization"], f"Bearer {KEY}")
        self.assertNotIn(KEY, text)
        self.assertEqual(json.loads(text)["model"], {"api": "openai", "model": "m", "options": {}})

    def test_a_proxy_never_sees_the_key(self) -> None:
        proxy = Provider()
        thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        proxy.answers.append((200, openai_answer({"content": "from the proxy"}), {}))
        address = f"http://127.0.0.1:{proxy.server_port}"
        names = ("http_proxy", "https_proxy", "all_proxy")
        env = {name: address for name in (*names, *map(str.upper, names))} | {"no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, env):
            self.answer(openai_answer({"content": "direct"}))
            self.assertEqual(self.model().complete([user("Hi")]).text, "direct")
            self.assertEqual(proxy.seen, [])
            # https still uses the proxy, which is asked only for a tunnel.
            error = self.failure(self.model(base_url="https://provider.invalid/v1", retries=0))
        self.assertEqual(error.kind, "network")
        self.assertEqual([path for path, _, _ in proxy.seen], ["provider.invalid:443"])
        self.assertNotIn(KEY, str(proxy.seen))

    def test_no_form_of_the_key_leaves_the_client(self) -> None:
        def escaped(text: str) -> str:
            return "".join(f"\\u{ord(c):04x}" for c in text)

        for key in (KEY, "k-1/2"):
            forms = [key, escaped(key), key[:4] + "***" + key[-4:], key[:4] + "..." + key[-2:], "…" + key[-4:]]
            for form in forms:
                with self.subTest(key=key, form=form), mock.patch.dict(os.environ, {"TEST_KEY": key}):
                    self.provider.answers.clear()
                    path = self.folder / "run.json"
                    path.unlink(missing_ok=True)
                    recorder = RecordingClient(self.model(retries=0), path)
                    # The body is raw JSON, so that the escapes arrive as such.
                    self.answer('{"error": {"message": "bad key %s."}}' % form, 400)
                    self.answer('{"error": "bad key %s."}' % form, 500)
                    call = {"function": {"name": form, "arguments": '{"%s": ["%s"]}' % (form, form)}}
                    cut = {"function": {"name": "x", "arguments": '{"a": "%s' % form}}
                    self.answer(openai_answer({"content": f"It is {form}.", "tool_calls": [call, cut]}))
                    for _ in range(2):
                        with self.assertRaises(ModelError) as caught:
                            recorder.complete([user("Hi")])
                        self.assertTrue(str(caught.exception).endswith("bad key [redacted]."), caught.exception)
                    response = recorder.complete([user("Hi")])
                    self.assertEqual(response.text, "It is [redacted].")
                    self.assertEqual(response.tool_calls[0].arguments, {"[redacted]": ["[redacted]"]})
                    self.assertEqual(response.tool_calls[1].arguments, '{"a": "[redacted]')
                    for each in (key, escaped(key), form):
                        self.assertNotIn(each, path.read_text())
                        self.assertNotIn(each, str(response))

    def test_settings_that_cannot_work_are_refused(self) -> None:
        cases: list[dict[str, Any]] = [
            {"api": "other"},
            {"model": ""},
            {"base_url": "http://example.com/v1"},
            {"timeout_s": 0},
            {"options": {"stream": True}},
        ]
        for case in cases:
            with self.subTest(case), self.assertRaises(ValueError):
                ModelSettings(**{"api": "openai", "model": "m", **case})


class RecordingTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "run.json"

    def record(self, *texts: str) -> None:
        recorder = RecordingClient(ScriptedClient([ModelResponse(text) for text in texts]), self.path)
        for _ in texts:
            recorder.complete([user("same")], [TOOL])

    def test_a_replay_gives_the_same_responses(self) -> None:
        full = ModelResponse("t", (ToolCall("a", "x", {"é": [1]}), ToolCall("b", "x", "{")), TokenUsage(1, None), "m", "stop", [{"s": 1}])
        messages = [user("Hi")]
        recorder = RecordingClient(ScriptedClient([full, ModelResponse("end")]), self.path)
        recorder.complete(messages)
        messages.append(full.message())  # the recording must hold what was sent, not what came later
        recorder.complete(messages)
        replay = ReplayClient(self.path)
        self.assertEqual(replay.complete(messages[:1]), full)
        self.assertEqual(replay.complete(messages).text, "end")
        replay.check_finished()
        self.assertEqual(replay.about["model"], "scripted")

    def test_identical_requests_get_their_responses_in_order(self) -> None:
        self.record("one", "two")
        replay = ReplayClient(self.path)
        self.assertEqual([replay.complete([user("same")], [TOOL]).text for _ in range(2)], ["one", "two"])
        with self.assertRaisesRegex(RecordingMismatch, "has 2 turns, and the run asks for one more"):
            replay.complete([user("same")], [TOOL])

    def test_a_different_request_fails_and_says_what_differs(self) -> None:
        self.record("one")
        same = [user("same")]
        cases: list[tuple[list[Any], list[Any], str]] = [
            ([user("sane")], [TOOL], r'messages\[0\]\.content, character 2: recorded "same", now "sane"'),
            ([*same, user("more")], [TOOL], "messages: recorded 1 items, now 2"),
            (same, [], "tools: recorded 1 items, now 0"),
            (same, [{**TOOL, "strict": True}], r"tools\[0\]\.strict: not in the recording, now true"),
            ([{"role": "user"}], [TOOL], r'messages\[0\]\.content: recorded "same", now missing'),
        ]
        replay = ReplayClient(self.path)
        for messages, tools, expected in cases:
            with self.subTest(expected), self.assertRaisesRegex(RecordingMismatch, f"turn 1 of the recording. {expected}"):
                replay.complete(messages, tools)
        with self.assertRaisesRegex(RecordingMismatch, "1 of 1 recorded turns not used"):
            replay.check_finished()

    def test_parallel_turns_replay_in_any_order_and_the_others_do_not(self) -> None:
        both = threading.Barrier(2, timeout=5)

        def script(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
            if messages[0]["content"] != "last":
                both.wait()
            return ModelResponse("re: " + messages[0]["content"])

        recorder = RecordingClient(ScriptedClient(script), self.path)
        threads = [threading.Thread(target=recorder.complete, args=([user(name)],)) for name in "ab"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        recorder.complete([user("last")])

        for order in ("ab", "ba"):
            replay = ReplayClient(self.path)
            with self.assertRaises(RecordingMismatch):
                replay.complete([user("last")])
            self.assertEqual([replay.complete([user(name)]).text for name in order], [f"re: {name}" for name in order])
            self.assertEqual(replay.complete([user("last")]).text, "re: last")

    def test_an_error_of_the_model_is_replayed_too(self) -> None:
        def fail(messages: Any, tools: Any) -> ModelResponse:
            raise ModelError("rate_limit", "too many", 429)

        with self.assertRaises(ModelError):
            RecordingClient(ScriptedClient(fail), self.path).complete([user("Hi")])
        with self.assertRaises(ModelError) as caught:
            ReplayClient(self.path).complete([user("Hi")])
        self.assertEqual((caught.exception.kind, str(caught.exception), caught.exception.status), ("rate_limit", "too many", 429))

    def test_a_recording_is_never_replaced(self) -> None:
        self.record("one")
        with self.assertRaisesRegex(FileExistsError, "Delete it or choose another file"):
            RecordingClient(ScriptedClient([]), self.path)
        self.path.write_text("something else")
        with self.assertRaises(FileExistsError):
            RecordingClient(ScriptedClient([]), self.path)

    def test_an_attempt_without_a_key_does_not_block_the_next_one(self) -> None:
        with self.assertRaises(ModelError):
            RecordingClient(HttpModel(ModelSettings("openai", "m", key_env="PLOTARMOR_TEST_NO_KEY")), self.path).complete([user("Hi")])
        self.record("one")
        self.assertEqual(ReplayClient(self.path).complete([user("same")], [TOOL]).text, "one")

    def test_a_changed_recording_is_refused_until_the_edit_is_accepted(self) -> None:
        self.record("one", "two")
        good = self.path.read_text()

        def change(edit: Any) -> str:
            data = json.loads(good)
            edit(data)
            return json.dumps(data)

        def shorten(data: Any) -> None:
            data["turns"].pop()

        def reword(data: Any) -> None:
            data["turns"][1]["response"]["text"] = "2"

        def rename(data: Any) -> None:
            data["model"]["model"] = "a better one"

        for edit in (shorten, reword, rename):
            with self.subTest(edit.__name__):
                self.path.write_text(change(edit))
                with self.assertRaises(ValueError) as caught:
                    ReplayClient(self.path)
                self.assertIn(f"python -m plotarmor.models accept {self.path}", str(caught.exception))
        self.path.write_text(change(shorten))
        with self.assertRaisesRegex(ValueError, "2 turns were recorded and it has 1"):
            ReplayClient(self.path)
        with self.assertRaises(FileExistsError):
            RecordingClient(ScriptedClient([]), self.path)

        self.path.write_text(change(reword))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(accept_main(["accept", str(self.path)]), 0)
        replay = ReplayClient(self.path)
        self.assertEqual([replay.complete([user("same")], [TOOL]).text for _ in range(2)], ["one", "2"])
        self.assertTrue(replay.edited)

        # Spaces and the order of the keys are not a change, and half a file cannot be accepted.
        self.path.write_text(json.dumps(json.loads(good), sort_keys=True))
        self.assertFalse(ReplayClient(self.path).edited)
        self.path.write_text(good[:-20])
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(accept_main(["accept", str(self.path)]), 1)
        self.assertIn("Record it again", said.getvalue())
        self.assertEqual(self.path.read_text(), good[:-20])

    def test_the_digest_is_about_the_values_and_not_their_spelling(self) -> None:
        big = 2**60 + 1  # models send such ids, though canonical JSON has no number for them
        ask = [{**user("one"), "id": big, "rate": 1.0}]
        RecordingClient(ScriptedClient([ModelResponse("yes")]), self.path).complete(ask)
        self.path.write_text(self.path.read_text().replace('"rate": 1.0', '"rate": 1.00e0'))
        self.assertEqual(ReplayClient(self.path).complete(ask).text, "yes")
        self.path.write_text(self.path.read_text().replace(str(big), str(big + 1)))
        with self.assertRaisesRegex(ValueError, "was changed after the recording"):
            ReplayClient(self.path)

    def test_a_cancelled_request_leaves_a_recording_that_works(self) -> None:
        def script(messages: list[dict[str, Any]], tools: Any) -> ModelResponse:
            if messages[0]["content"] == "cancel":
                raise asyncio.CancelledError
            return ModelResponse("re: " + messages[0]["content"])

        recorder = RecordingClient(ScriptedClient(script), self.path)
        recorder.complete([user("a")])
        with self.assertRaises(asyncio.CancelledError):
            recorder.complete([user("cancel")])
        recorder.complete([user("b")])
        replay = ReplayClient(self.path)
        self.assertEqual([replay.complete([user(name)]).text for name in "ab"], ["re: a", "re: b"])
        replay.check_finished()

    def test_a_file_that_is_no_recording_is_refused(self) -> None:
        for text in ('{"version": 1}', "[]", '{"version": 2, "model": {}, "turns": [{}]}'):
            with self.subTest(text), self.assertRaisesRegex(ValueError, "Record it again"):
                self.path.write_text(text)
                ReplayClient(self.path)


if __name__ == "__main__":
    unittest.main()
