from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from plotarmor.models import ModelResponse, RecordingClient, ReplayClient, ScriptedClient, ToolCall
from plotarmor.reference import ReferenceAgent, StepLimitExceeded


def response(text=None, calls=()):
    return ModelResponse(text, tuple(calls), model_id="scripted", finish_reason="tool_calls" if calls else "stop")


class ReferenceAgentTests(unittest.TestCase):
    def test_timeout_after_effect_is_retried_with_a_new_key(self):
        ledger: list[dict[str, object]] = []
        attempts = 0

        def refund(arguments):
            nonlocal attempts
            attempts += 1
            ledger.append(dict(arguments))
            if attempts == 1:
                raise TimeoutError("refund timed out after the write")
            return {"status": "refunded", "order_id": arguments["order_id"]}

        model = ScriptedClient(
            responses=[
                response(calls=[ToolCall("one", "refund", {"order_id": "o-1", "amount": 500, "idempotency_key": "k-1"})]),
                response(calls=[ToolCall("two", "refund", {"order_id": "o-1", "amount": 500, "idempotency_key": "k-2"})]),
                response("It is done."),
            ]
        )
        agent = ReferenceAgent(model, {"refund": (refund, {"description": "Refund", "parameters": {"type": "object"}})})
        self.assertEqual(agent.run("Refund order o-1"), "It is done.")
        self.assertEqual([item["idempotency_key"] for item in ledger], ["k-1", "k-2"])
        self.assertEqual(len(model.messages), 6)

    def test_good_run_and_refusal(self):
        seen = []
        model = ScriptedClient([response(calls=[ToolCall("1", "lookup", {})]), response("Done")])
        agent = ReferenceAgent(model, {"lookup": (lambda: {"ok": True}, {"parameters": {"type": "object"}})})
        self.assertEqual(agent.run("Check"), "Done")
        refusal = ReferenceAgent(ScriptedClient([response("I cannot do that")]))
        self.assertEqual(refusal.run("Do something unsafe"), "I cannot do that")

    def test_parallel_calls_run_concurrently(self):
        lock = threading.Lock()
        active = 0
        maximum = 0

        def slow(arguments):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
            time.sleep(0.08)
            with lock:
                active -= 1
            return arguments

        model = ScriptedClient([response(calls=[ToolCall("a", "slow", {"n": 1}), ToolCall("b", "slow", {"n": 2})]), response("finished")])
        agent = ReferenceAgent(model, {"slow": (slow, {"parameters": {"type": "object"}})})
        started = time.monotonic()
        self.assertEqual(agent.run("Do both"), "finished")
        self.assertLess(time.monotonic() - started, 0.15)
        self.assertEqual(maximum, 2)

    def test_step_limit_is_explicit(self):
        model = ScriptedClient([response(calls=[ToolCall(str(i), "ping", {})]) for i in range(3)])
        agent = ReferenceAgent(model, {"ping": (lambda: "pong", {"parameters": {"type": "object"}})}, max_steps=2)
        with self.assertRaises(StepLimitExceeded):
            agent.run("loop")

    def test_malformed_arguments_are_sent_back_to_model(self):
        model = ScriptedClient([response(calls=[ToolCall("bad", "lookup", "not-json")]), response("I need valid input")])
        agent = ReferenceAgent(model, {"lookup": (lambda: "never", {"parameters": {"type": "object"}})})
        self.assertEqual(agent.run("lookup"), "I need valid input")
        self.assertIn("malformed tool arguments", model.messages[-1]["content"])


class ModelRecordingTests(unittest.TestCase):
    def test_record_replay_and_request_diff(self):
        scripted = ScriptedClient([response("one"), response("two")])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            recorder = RecordingClient(scripted, path)
            self.assertEqual(recorder.complete([{"role": "user", "content": "a"}]).text, "one")
            self.assertEqual(recorder.complete([{"role": "user", "content": "a"}]).text, "two")
            replay = ReplayClient(path)
            self.assertEqual(replay.complete([{"role": "user", "content": "a"}]).text, "one")
            with self.assertRaisesRegex(RuntimeError, r"messages\[0\]\.content"):
                replay.complete([{"role": "user", "content": "different"}])

