"""ADAPT-003: the Anthropic SDK adapter, its example, the tool runner, and the manual loop."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from plotarmor.adapters import anthropic as adapter
from plotarmor.runtime import Armor

try:
    import anthropic  # noqa: F401
    import httpx2  # noqa: F401

    HAS_ANTHROPIC = True
except ImportError:
    HAS_ANTHROPIC = False

ROOT = Path(__file__).parents[1]
EXAMPLE_PATH = ROOT / "examples" / "anthropic" / "example.py"


def _load_example() -> Any:
    spec = importlib.util.spec_from_file_location("examples_anthropic_example", EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EXAMPLE = _load_example() if HAS_ANTHROPIC else None


def _reply(
    tool_uses: list[tuple[str, str, dict[str, Any]]],
    stop_reason: str,
    *,
    text: str = "",
) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if text:
        content.append({"type": "text", "text": text})
    for call_id, name, arguments in tool_uses:
        content.append({"type": "tool_use", "id": call_id, "name": name, "input": arguments})
    return {
        "id": f"msg-{tool_uses[0][0] if tool_uses else 'final'}",
        "type": "message",
        "role": "assistant",
        "model": "claude-synthetic",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


@unittest.skipUnless(HAS_ANTHROPIC, "the anthropic extra is not installed")
class AnthropicAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        logging.getLogger("anthropic.lib.tools._beta_runner").setLevel(logging.CRITICAL)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.armor = Armor.local("test-agent", folder=self.folder)
        self.addCleanup(self.armor.events.close)

    def test_wrap_keeps_name_description_schema_and_kind(self) -> None:
        from anthropic import beta_async_tool, beta_tool

        @beta_tool
        def lookup_order(order_id: str, full: bool = False) -> str:
            """Look up one order."""
            return order_id

        @beta_async_tool
        async def alookup_order(order_id: str) -> str:
            """Look up one order."""
            return order_id

        for original in (lookup_order, alookup_order):
            wrapped = adapter.wrap(self.armor, [original])[0]
            self.assertIs(type(wrapped), type(original))
            self.assertEqual(wrapped.to_dict(), original.to_dict())

    def test_native_name_preserves_the_previous_tool_digest(self) -> None:
        from anthropic import beta_tool

        @beta_tool
        def lookup_order(order_id: str) -> dict[str, Any]:
            """Look up one order."""
            return {"order_id": order_id}

        baseline = Armor.local("baseline-agent", folder=self.folder / "baseline")
        self.addCleanup(baseline.events.close)
        baseline.tool(lookup_order.func)
        adapter.wrap(self.armor, [lookup_order])
        self.assertEqual(
            self.armor.tools["lookup_order"].definition.digest(),
            baseline.tools["lookup_order"].definition.digest(),
        )


        for loop in ("runner", "manual"):
            for async_ in (False, True):
                for mode, refunds in (("observe", 2), ("guard", 1)):
                    with self.subTest(loop=loop, mode=mode, async_=async_):
                        result = EXAMPLE.run(mode, async_=async_, loop=loop)
                        self.assertEqual(len(result["refunds"]), refunds)
                        self.assertEqual(result["final"], "I refunded 50 for order-100.")
                        calls = [event.body for event in result["events"] if event.body.kind == "tool_call"]
                        self.assertEqual([call.model_call_id for call in calls], ["toolu_1", "toolu_2"])
                        self.assertEqual({event.run_id for event in result["events"]}, {result["run_id"]})
                        finished = [
                            event.body
                            for event in result["events"]
                            if event.body.kind == "tool_result" and event.body.status.value == "ok"
                        ]
                        self.assertEqual(len(finished), 1)
                        self.assertIn(f"refund-{refunds}", str(finished[0].result.value))
                        usage = [event.body for event in result["events"] if event.body.kind == "model_usage"]
                        self.assertEqual(len(usage), 3)
                        self.assertEqual({entry.model for entry in usage}, {"claude-synthetic"})
                        final = [
                            event.body
                            for event in result["events"]
                            if event.body.kind == "message" and event.body.final
                        ]
                        self.assertEqual(final[0].content.value, "I refunded 50 for order-100.")

    def test_result_and_exception_reach_the_framework_unchanged(self) -> None:
        from anthropic import Anthropic, beta_async_tool, beta_tool

        value = {"order_id": "order-1", "paid": True}
        boom = LookupError("the ledger is closed")

        @beta_tool
        def paid(order_id: str) -> dict[str, Any]:
            """Is the order paid?"""
            return value

        @beta_tool
        def fail(order_id: str) -> dict[str, Any]:
            """Fail like a broken ledger."""
            raise boom

        @beta_async_tool
        async def apaid(order_id: str) -> dict[str, Any]:
            """Is the order paid?"""
            return value

        @beta_async_tool
        async def afail(order_id: str) -> dict[str, Any]:
            """Fail like a broken ledger."""
            raise boom

        tools = adapter.wrap(self.armor, [paid, fail, apaid, afail])
        use = SimpleNamespace(id="toolu-1", input={"order_id": "order-1"})
        with self.armor.run() as run:
            self.assertIs(tools[0].call({"order_id": "order-1"}), value)
            with self.assertRaises(LookupError) as caught:
                tools[1].call({"order_id": "order-1"})
            self.assertIs(caught.exception, boom)
            self.assertIs(adapter.call(run, tools[0], use), value)
            with self.assertRaises(LookupError) as caught_call:
                adapter.call(run, tools[1], use)
            self.assertIs(caught_call.exception, boom)
            self.assertIs(asyncio.run(tools[2].call({"order_id": "order-1"})), value)
            self.assertIs(asyncio.run(adapter.acall(run, tools[2], use)), value)
            with self.assertRaises(LookupError) as caught_async:
                asyncio.run(tools[3].call({"order_id": "order-1"}))
            self.assertIs(caught_async.exception, boom)
            with self.assertRaises(LookupError) as caught_acall:
                asyncio.run(adapter.acall(run, tools[3], use))
            self.assertIs(caught_acall.exception, boom)
        self.assertEqual({event.run_id for event in self.armor.read(run.id)}, {run.id})

        seen_bodies: list[dict[str, Any]] = []

        def handler(request: Any) -> Any:
            seen_bodies.append(json.loads(request.content))
            if len(seen_bodies) == 1:
                return httpx2.Response(
                    200,
                    json=_reply([("toolu-1", "fail", {"order_id": "order-1"})], "tool_use"),
                )
            return httpx2.Response(200, json=_reply([], "end_turn", text="Done."))

        client = Anthropic(
            api_key="synthetic",
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        self.addCleanup(client.close)
        with self.armor.run() as run:
            runner = adapter.tool_runner(
                run,
                client,
                max_tokens=100,
                model="claude-synthetic",
                messages=[{"role": "user", "content": "check"}],
                tools=[tools[1]],
            )
            runner.until_done()
        self.assertEqual(len(seen_bodies), 2)
        sent = seen_bodies[1]["messages"][-1]["content"][0]
        self.assertIs(sent["is_error"], True)
        self.assertIn("LookupError", sent["content"])
        self.assertIn("the ledger is closed", sent["content"])
        self.assertEqual({event.run_id for event in self.armor.read(run.id)}, {run.id})

    def test_parallel_tool_calls_stay_in_the_same_run(self) -> None:
        from anthropic import Anthropic, beta_async_tool, beta_tool

        use_a = SimpleNamespace(id="toolu-a", input={"order_id": "order-100", "amount": 50})
        use_b = SimpleNamespace(id="toolu-b", input={"order_id": "order-100"})

        @beta_async_tool(name="look_up_order")
        async def alook_up_order(order_id: str) -> str:
            """Look up one order."""
            return order_id

        ledger = EXAMPLE.Ledger()
        armor = Armor.local("parallel-agent", folder=self.folder / "parallel")
        self.addCleanup(armor.events.close)
        wrapped = adapter.wrap(
            armor,
            [EXAMPLE.make_tool(ledger, async_=True), alook_up_order],
            declare={
                "create_refund": {
                    "side_effect": "irreversible",
                    "identity_fields": "order_id",
                    "content_fields": "amount",
                    "timeout_ms": 5_000,
                    "read_back": ledger.read_back,
                    "not_applicable": EXAMPLE.NOT_APPLICABLE,
                },
                "look_up_order": {"side_effect": "read"},
            },
        )
        async def parallel() -> None:
            await asyncio.gather(
                adapter.acall(run, wrapped[0], use_a),
                adapter.acall(run, wrapped[1], use_b),
            )

        with armor.run(task_id="ticket-1", requests=[EXAMPLE.REQUEST]) as run:
            asyncio.run(parallel())
        events = armor.read(run.id)
        calls = [event.body for event in events if event.body.kind == "tool_call"]
        self.assertEqual({call.model_call_id for call in calls}, {"toolu-a", "toolu-b"})
        self.assertEqual({event.run_id for event in events}, {run.id})
        self.assertEqual(len(ledger.refunds), 1)

        @beta_tool
        def look_up_order(order_id: str) -> str:
            """Look up one order."""
            return order_id

        ledger_runner = EXAMPLE.Ledger()
        armor_runner = Armor.local("runner-agent", folder=self.folder / "runner")
        self.addCleanup(armor_runner.events.close)
        runner_tool = adapter.wrap(
            armor_runner,
            [EXAMPLE.make_tool(ledger_runner), look_up_order],
            declare={
                "create_refund": {
                    "side_effect": "irreversible",
                    "identity_fields": "order_id",
                    "content_fields": "amount",
                    "timeout_ms": 5_000,
                    "read_back": ledger_runner.read_back,
                    "not_applicable": EXAMPLE.NOT_APPLICABLE,
                },
                "look_up_order": {"side_effect": "read"},
            },
        )
        bodies: list[dict[str, Any]] = []

        def handler(request: Any) -> Any:
            bodies.append(json.loads(request.content))
            if len(bodies) == 1:
                return httpx2.Response(
                    200,
                    json=_reply(
                        [
                            ("toolu-a", "create_refund", use_a.input),
                            ("toolu-b", "look_up_order", use_b.input),
                        ],
                        "tool_use",
                    ),
                )
            return httpx2.Response(200, json=_reply([], "end_turn", text="Done."))

        client = Anthropic(
            api_key="synthetic",
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        self.addCleanup(client.close)
        with armor_runner.run(task_id="ticket-1", requests=[EXAMPLE.REQUEST]) as run:
            runner = adapter.tool_runner(
                run,
                client,
                max_tokens=100,
                model="claude-synthetic",
                messages=[{"role": "user", "content": "refund"}],
                tools=runner_tool,
            )
            runner.until_done()
        events = armor_runner.read(run.id)
        calls = [event.body for event in events if event.body.kind == "tool_call"]
        self.assertEqual({call.model_call_id for call in calls}, {"toolu-a", "toolu-b"})
        self.assertEqual({event.run_id for event in events}, {run.id})


class AnthropicMissingExtraTest(unittest.TestCase):
    def test_the_error_names_the_extra(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        armor = Armor.local("test-agent", folder=Path(folder.name))
        self.addCleanup(armor.events.close)
        import builtins

        original = builtins.__import__

        def blocked(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "anthropic" or name.startswith("anthropic."):
                raise ImportError("anthropic is blocked")
            return original(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=blocked), self.assertRaisesRegex(
            ImportError, r"-e '\.\[anthropic\]'"
        ):
            adapter.wrap(armor, [])


if __name__ == "__main__":
    unittest.main()
