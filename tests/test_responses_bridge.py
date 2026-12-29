"""Somebody else's chat loop on a server that speaks only the Responses API. No real model."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from measurements.responses_bridge import CapReached, ChatClient, Ledger, ProviderError
from tests.test_models_responses import KEY, Provider, call, events, message, refuse, stream, wire

TOOLS = [{"type": "function", "function": {"name": "look_up", "description": "Look up", "parameters": {"type": "object"}}}]
HI = [{"role": "user", "content": "Hi"}]


class BridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "spent.jsonl"
        self.provider = Provider()
        thread = threading.Thread(target=self.provider.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        patch = mock.patch.dict(os.environ, {"OPENAI_API_KEY": KEY})
        patch.start()
        self.addCleanup(patch.stop)

    def client(self, cap: float = 100.0) -> ChatClient:
        # One dollar for each token, and an answer has at most 50.
        ledger = Ledger(self.path, cap, 1e6, 1e6, 50, model="m-1")
        return ChatClient(ledger, base_url=f"http://127.0.0.1:{self.provider.server_port}/v1", api_key="unused")

    def ask(self, client: ChatClient, messages: list[Any] = HI) -> Any:
        extra = {"reasoning": {"effort": "none"}, "max_tokens": 4096}
        return client.chat.completions.create(model="m-1", messages=messages, tools=[], tool_choice="auto", extra_body=extra)

    def test_a_turn_with_tools_there_and_back(self) -> None:
        self.provider.answers[:] = [
            stream(wire(events(message("Let me see."), call("a", '{"id": 1}'), call("b", '{"id": 2}')))),
            stream(wire(events(message("Done.")))),
        ]
        client = self.client(cap=1e9)
        first = client.chat.completions.create(model="m-1", messages=HI, tools=TOOLS, extra_body={"reasoning": {"effort": "none"}})
        said = first.choices[0].message
        self.assertEqual([(c.id, c.function.name, json.loads(c.function.arguments)) for c in said.tool_calls], [("a", "look_up", {"id": 1}), ("b", "look_up", {"id": 2})])
        self.assertEqual((first.usage.prompt_tokens, first.usage.completion_tokens, first.usage.completion_tokens_details.reasoning_tokens), (90, 40, 25))
        calls = [{"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}} for c in said.tool_calls]
        results = [{"role": "tool", "tool_call_id": c.id, "content": "one"} for c in said.tool_calls]
        last = self.ask(client, [*HI, {"role": "assistant", "content": said.content, "tool_calls": calls}, *results])
        self.assertEqual((last.choices[0].message.content, last.choices[0].message.tool_calls), ("Done.", None))
        body = self.provider.seen[1][2]
        self.assertEqual([i["type"] for i in body["input"]], ["message", "message", "function_call", "function_call", "function_call_output", "function_call_output"])
        self.assertEqual((body["reasoning"], "max_tokens" in body), ({"effort": "none"}, False))

    def test_a_failed_request_counts_in_full_and_keeps_its_status(self) -> None:
        self.provider.answers[:] = [refuse(502), stream(wire(events(message("ok"))))]
        client = self.client(cap=1e9)
        with self.assertRaises(ProviderError) as caught:
            self.ask(client)
        self.assertEqual(caught.exception.status_code, 502)
        failed = client._ledger.spent
        self.assertGreater(failed, 50)
        self.ask(client)
        self.assertEqual(client._ledger.spent, failed + 130)
        self.assertEqual(self.client(cap=1e9)._ledger.spent, failed + 130)  # read again from the file
        self.assertNotIn(KEY, self.path.read_text())

    def test_ambiguous_provider_fields_do_not_reduce_the_reservation(self) -> None:
        response = wire(events(message("done")))
        altered = response.replace(b'"model": "m-1"', b'"model": "wrong", "model": "m-1"')
        self.assertNotEqual(altered, response)
        self.provider.answers[:] = [stream(altered)]
        with self.assertRaises(ProviderError):
            self.ask(self.client(cap=1000))
        reserve, settle = map(json.loads, self.path.read_text().splitlines())
        self.assertFalse(settle["known"])
        self.assertEqual(settle["usd"], reserve["usd"])

    def test_response_must_be_an_object_not_a_list_of_pairs(self) -> None:
        usage = {"input_tokens": 0, "output_tokens": 0}
        for pairs in (
            [["model", "wrong"], ["model", "m-1"], ["usage", usage]],
            [["model", "m-1"], ["usage", {"input_tokens": 99999}], ["usage", usage]],
        ):
            with self.subTest(pairs=pairs):
                frame = {"type": "response.completed", "response": pairs}
                self.provider.answers[:] = [stream(wire([frame]))]
                with self.assertRaises(ProviderError):
                    self.ask(self.client(cap=1000))
                reserve, settle = map(json.loads, self.path.read_text().splitlines()[-2:])
                self.assertFalse(settle["known"])
                self.assertEqual(settle["usd"], reserve["usd"])

    def test_response_model_must_match_requested_model(self) -> None:
        self.provider.answers[:] = [stream(wire(events(message("done"), model="wrong")))]
        with self.assertRaises(CapReached):
            self.ask(self.client(cap=1000))
        reserve, settle = map(json.loads, self.path.read_text().splitlines())
        self.assertEqual((settle["kind"], settle["known"], settle["usd"]), ("settle", False, reserve["usd"]))

    def test_no_request_that_could_pass_the_cap(self) -> None:
        client = self.client(cap=40)
        with self.assertRaises(CapReached):
            self.ask(client)
        self.assertEqual(self.provider.seen, [])
        self.assertFalse(issubclass(CapReached, Exception))  # or the benchmark would try again


if __name__ == "__main__":
    unittest.main()
