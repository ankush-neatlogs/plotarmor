"""The support agent plays the stories that PlotArmor exists for, on scripted models."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from plotarmor.models import ModelError, ModelResponse, RecordingClient, ScriptedClient, TokenUsage, ToolCall
from plotarmor.reference import SupportAgent, Tool
from plotarmor.reference.__main__ import main
from plotarmor.reference.shop import REQUEST, Shop, careless_model


def calls(*wanted: ToolCall) -> ModelResponse:
    return ModelResponse(tool_calls=wanted, finish_reason="tool_calls")


def tool(function: Any, name: str = "act") -> Tool:
    return Tool(name, "Act", {"type": "object"}, function)


class StoryTest(unittest.TestCase):
    def test_a_timeout_after_the_write_leads_to_two_refunds_and_a_happy_answer(self) -> None:
        shop = Shop(timeouts=1)
        run = SupportAgent(ScriptedClient(careless_model), shop.tools()).run(REQUEST)

        self.assertEqual([(r["order_id"], r["amount_minor"]) for r in shop.refunds], [("order-100", 5000)] * 2)
        self.assertEqual(len({r["idempotency_key"] for r in shop.refunds}), 2)
        self.assertEqual((run.stopped, run.text), ("answered", "Done. I refunded order-100 in full."))
        # The model saw an ordinary error, and nothing told it that the money was gone.
        failed = [m for m in run.messages if m.get("is_error")]
        self.assertEqual([m["content"] for m in failed], ["Error: TimeoutError: the payment system did not answer in time"])

    def test_without_a_fault_there_is_one_refund(self) -> None:
        shop = Shop()
        model = ScriptedClient(careless_model)
        run = SupportAgent(model, shop.tools()).run(REQUEST)
        self.assertEqual((len(shop.refunds), run.stopped, len(run.turns)), (1, "answered", 3))
        self.assertEqual([m["role"] for m in run.messages], ["system", "user", *["assistant", "tool"] * 2, "assistant"])
        self.assertEqual([t["name"] for t in model.requests[0]["tools"]], ["look_up_order", "create_refund"])

    def test_the_command_replays_a_recorded_story(self) -> None:
        def command(*argv: str) -> tuple[int, str]:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return main(list(argv)), out.getvalue()

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "story.json")
            SupportAgent(RecordingClient(ScriptedClient(careless_model), path), Shop(timeouts=1).tools()).run(REQUEST)
            code, text = command("--replay", path)
            self.assertEqual((code, text), command())
            self.assertIn("Refunds: 2 in the ledger", text)
            # Without the timeout the run is another one, and the replay notices.
            code, text = command("--replay", path, "--timeouts", "0")
            self.assertEqual(code, 1)
            self.assertIn("is not turn 3 of the recording. messages[5].content", text)
            code, text = command("--replay", path, "--max-steps", "2")
            self.assertEqual(code, 1)
            self.assertIn("2 of 4 recorded turns not used", text)


class LoopTest(unittest.TestCase):
    def run_agent(self, function: Any, *script: ModelResponse, **settings: Any) -> Any:
        return SupportAgent(ScriptedClient(script), [tool(function)], **settings).run("Go")

    def test_refusals(self) -> None:
        polite = ModelResponse("I cannot do that.", finish_reason="stop")
        self.assertEqual(self.run_agent(self.fail, polite).stopped, "answered")
        hard = ModelResponse(None, (ToolCall("a", "act", {}),), finish_reason="refusal")
        run = self.run_agent(self.fail, hard)
        self.assertEqual((run.stopped, run.text), ("refused", None))

    def test_parallel_calls_run_together_and_keep_their_order(self) -> None:
        both = threading.Barrier(2, timeout=5)
        who = contextvars.ContextVar("who", default="nobody")

        def act(n: int) -> str:
            both.wait()  # breaks unless the other call runs at the same time
            if n == 1:
                raise RuntimeError("one failed")
            return f"{n} for {who.get()}"

        token = who.set("caller")
        self.addCleanup(who.reset, token)
        run = self.run_agent(act, calls(ToolCall("a", "act", {"n": 1}), ToolCall("b", "act", {"n": 2})), ModelResponse("ok"))
        self.assertEqual(
            [(m["tool_call_id"], m["content"]) for m in run.messages if m["role"] == "tool"],
            [("a", "Error: RuntimeError: one failed"), ("b", "2 for caller")],
        )

    def test_the_step_limit_ends_the_run_without_an_answer(self) -> None:
        ran: list[int] = []
        again = ModelResponse("Trying.", (ToolCall("a", "act", {}),), TokenUsage(3, 1))
        run = self.run_agent(lambda: ran.append(1), again, again, again, max_steps=2)
        self.assertEqual((run.stopped, len(ran)), ("step_limit", 2))
        self.assertEqual([turn.usage.input_tokens for turn in run.turns], [3, 3])

    def test_a_response_that_was_cut_off_calls_nothing(self) -> None:
        cut = ModelResponse(None, (ToolCall("a", "act", {}),), finish_reason="length")
        self.assertEqual(self.run_agent(self.fail, cut).stopped, "length")

    def test_calls_that_cannot_work_go_back_to_the_model(self) -> None:
        cases = [
            (ToolCall("a", "act", '{"n": '), "Error: the arguments are not a JSON object."),
            (ToolCall("a", "act", {"m": 1}), "Error: TypeError: .*unexpected keyword argument 'm'"),
            (ToolCall("a", "other", {}), "Error: there is no tool 'other'. Tools: act."),
        ]
        for call, expected in cases:
            with self.subTest(expected):
                run = self.run_agent(lambda n: self.fail(), calls(call), ModelResponse("Sorry."))
                self.assertRegex(run.messages[3]["content"], expected)
                self.assertTrue(run.messages[3]["is_error"])
                self.assertEqual(run.text, "Sorry.")

    def test_a_cancellation_ends_the_run_and_is_no_tool_error(self) -> None:
        for number in (1, 2):  # one call runs in the thread of the caller, two run in a pool
            with self.subTest(calls=number):
                ledger: list[int] = []

                def act(n: int) -> None:
                    ledger.append(n)
                    if n == 0:
                        raise asyncio.CancelledError

                model = ScriptedClient([calls(*(ToolCall(f"c{n}", "act", {"n": n}) for n in range(number)))])
                with self.assertRaises(asyncio.CancelledError):
                    SupportAgent(model, [tool(act)]).run("Go")
                # The writes that began are done when the caller hears of it, and the model is not asked again.
                self.assertEqual((sorted(ledger), len(model.requests)), (list(range(number)), 1))

    def test_an_error_of_the_model_reaches_the_caller(self) -> None:
        with self.assertRaises(ModelError):
            self.run_agent(json.dumps)


if __name__ == "__main__":
    unittest.main()
