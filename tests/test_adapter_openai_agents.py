"""ADAPT-002: the OpenAI Agents SDK adapter, its example, and its failure paths."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.adapters import openai_agents as adapter
from plotarmor.contract import Verdict
from plotarmor.runtime import Armor

try:
    import agents  # noqa: F401
    import openai  # noqa: F401

    HAS_OPENAI_AGENTS = True
except ImportError:
    HAS_OPENAI_AGENTS = False

ROOT = Path(__file__).parents[1]
EXAMPLE_PATH = ROOT / "examples" / "openai_agents" / "example.py"


def _load_example() -> Any:
    spec = importlib.util.spec_from_file_location("examples_openai_agents_example", EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EXAMPLE = _load_example() if HAS_OPENAI_AGENTS else None


@unittest.skipUnless(HAS_OPENAI_AGENTS, "the openai-agents extra is not installed")
class OpenAIAgentsAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.armor = Armor.local("test-agent", folder=self.folder)
        self.addCleanup(self.armor.events.close)

    def test_wrap_keeps_name_description_and_schema(self) -> None:
        from agents import function_tool

        @function_tool
        def lookup_order(order_id: str, full: bool = False) -> dict[str, Any]:
            """Look up one order."""
            return {"order_id": order_id, "full": full}

        wrapped = adapter.wrap(self.armor, [lookup_order])[0]
        self.assertEqual(wrapped.name, lookup_order.name)
        self.assertEqual(wrapped.description, lookup_order.description)
        self.assertEqual(wrapped.params_json_schema, lookup_order.params_json_schema)
        self.assertIsInstance(wrapped, type(lookup_order))
        self.assertEqual(adapter.wrap(self.armor, {"lookup_order": lookup_order})["lookup_order"].name, "lookup_order")

    def test_native_name_preserves_the_previous_tool_digest(self) -> None:
        from agents import function_tool

        @function_tool
        def lookup_order(order_id: str) -> dict[str, Any]:
            """Look up one order."""
            return {"order_id": order_id}

        baseline = Armor.local("baseline-agent", folder=self.folder / "baseline")
        self.addCleanup(baseline.events.close)
        baseline.tool(lookup_order.__wrapped__)
        adapter.wrap(self.armor, [lookup_order])
        self.assertEqual(
            self.armor.tools["lookup_order"].definition.digest(),
            baseline.tools["lookup_order"].definition.digest(),
        )


        for async_ in (False, True):
            for mode, refunds, verdict in (("observe", 2, Verdict.BLOCK), ("guard", 1, Verdict.WARN)):
                with self.subTest(mode=mode, async_=async_):
                    result = EXAMPLE.run(mode, async_=async_)
                    self.assertEqual(len(result["refunds"]), refunds)
                    self.assertEqual(result["final"], "I refunded 50 for order-100.")
                    self.assertIs(result["report"].verdict, verdict)
                    calls = [event.body for event in result["events"] if event.body.kind == "tool_call"]
                    self.assertEqual([call.model_call_id for call in calls], ["call-1", "call-2"])
                    self.assertEqual({event.run_id for event in result["events"]}, {result["run_id"]})
                    last = next(item for item in result["outputs"] if item["call_id"] == "call-2")
                    self.assertIn(f"'refund_id': 'refund-{refunds}'", str(last["output"]))
                    final_messages = [
                        event.body
                        for event in result["events"]
                        if event.body.kind == "message" and event.body.final
                    ]
                    self.assertEqual(final_messages[0].content.value, "I refunded 50 for order-100.")
                    usage = [event.body for event in result["events"] if event.body.kind == "model_usage"]
                    self.assertTrue(usage)
                    self.assertEqual({entry.model for entry in usage}, {"scripted"})

    def test_result_and_exception_reach_the_framework_unchanged(self) -> None:
        from agents import Agent, Runner, function_tool, set_tracing_disabled
        from agents.testing import ModelStep, ScriptedModel, function_call
        from agents.tool_context import ToolContext
        from agents.usage import Usage

        set_tracing_disabled(True)
        value = {"order_id": "order-1", "paid": True}
        boom = LookupError("the ledger is closed")

        @function_tool(failure_error_function=None)
        def paid(order_id: str) -> dict[str, Any]:
            """Is the order paid?"""
            return value

        @function_tool(failure_error_function=None)
        def fail(order_id: str) -> dict[str, Any]:
            """Fail like a broken ledger."""
            raise boom

        @function_tool(failure_error_function=None)
        async def apaid(order_id: str) -> dict[str, Any]:
            """Is the order paid?"""
            return value

        @function_tool(failure_error_function=None)
        async def afail(order_id: str) -> dict[str, Any]:
            """Fail like a broken ledger."""
            raise boom

        tools = adapter.wrap(self.armor, [paid, fail, apaid, afail])
        context = ToolContext(
            context=None,
            usage=Usage(),
            tool_name="paid",
            tool_call_id="call-1",
            tool_arguments="{}",
        )
        with self.armor.run() as run:
            self.assertIs(asyncio.run(tools[0].on_invoke_tool(context, '{"order_id": "order-1"}')), value)
            with self.assertRaises(LookupError) as caught:
                asyncio.run(tools[1].on_invoke_tool(context, '{"order_id": "order-1"}'))
            self.assertIs(caught.exception, boom)
            self.assertIs(asyncio.run(tools[2].on_invoke_tool(context, '{"order_id": "order-1"}')), value)
            with self.assertRaises(LookupError) as caught_async:
                asyncio.run(tools[3].on_invoke_tool(context, '{"order_id": "order-1"}'))
            self.assertIs(caught_async.exception, boom)
        self.assertEqual({event.run_id for event in self.armor.read(run.id)}, {run.id})

        model = ScriptedModel(
            [
                ModelStep(
                    output=[function_call("fail", {"order_id": "order-1"}, call_id="call-2")],
                    usage=Usage(),
                )
            ]
        )
        agent = Agent(name="test", model=model, tools=[tools[1]])
        with self.armor.run(requests=[]):
            with self.assertRaises(Exception) as runner_error:
                Runner.run_sync(agent, "check the order")
        self.assertIs(runner_error.exception.__cause__, boom)

    def test_parallel_tool_calls_stay_in_the_same_run(self) -> None:
        from agents import Agent, Runner, function_tool, set_tracing_disabled
        from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
        from agents.usage import Usage

        set_tracing_disabled(True)
        for async_ in (False, True):
            with self.subTest(async_=async_):
                ledger = EXAMPLE.Ledger()

                @function_tool
                def look_up_order(order_id: str) -> dict[str, Any]:
                    """Look up one order."""
                    return {"order_id": order_id, "paid": True}

                armor = Armor.local("parallel-agent", folder=self.folder / f"parallel-{async_}")
                self.addCleanup(armor.events.close)
                wrapped = adapter.wrap(
                    armor,
                    [EXAMPLE.make_tool(ledger, async_=async_), look_up_order],
                    declare={
                        "create_refund": {
                            "side_effect": "irreversible",
                            "identity_fields": "order_id",
                            "content_fields": "amount",
                            "effect_id_field": "refund_id",
                            "timeout_ms": 5_000,
                            "read_back": ledger.read_back,
                            "not_applicable": EXAMPLE.NOT_APPLICABLE,
                        },
                        "look_up_order": {"side_effect": "read"},
                    },
                )
                usage = Usage(input_tokens=4, output_tokens=1, total_tokens=5)
                model = ScriptedModel(
                    [
                        ModelStep(
                            output=[
                                function_call(
                                    "create_refund",
                                    {"order_id": "order-100", "amount": 50},
                                    call_id="call-a",
                                ),
                                function_call("look_up_order", {"order_id": "order-100"}, call_id="call-b"),
                            ],
                            usage=usage,
                        ),
                        ModelStep(output=[assistant_message("I refunded 50 for order-100.")], usage=usage),
                    ]
                )
                agent = Agent(name="parallel", model=model, tools=wrapped)
                if async_:

                    async def go() -> Any:
                        async with armor.run(task_id="ticket-1", requests=[EXAMPLE.REQUEST]) as run:
                            result = await Runner.run(agent, "Please refund order-100.")
                            adapter.record(run, result, model="scripted")
                        return run

                    run = asyncio.run(go())
                else:
                    with armor.run(task_id="ticket-1", requests=[EXAMPLE.REQUEST]) as run:
                        result = Runner.run_sync(agent, "Please refund order-100.")
                        adapter.record(run, result, model="scripted")
                self.assertEqual(len(ledger.refunds), 1)
                events = armor.read(run.id)
                calls = [event.body for event in events if event.body.kind == "tool_call"]
                self.assertEqual({call.tool for call in calls}, {"create_refund", "look_up_order"})
                self.assertEqual({call.model_call_id for call in calls}, {"call-a", "call-b"})
                self.assertEqual({event.run_id for event in events}, {run.id})


class OpenAIAgentsMissingExtraTest(unittest.TestCase):
    def test_the_error_names_the_extra(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        armor = Armor.local("test-agent", folder=Path(folder.name))
        self.addCleanup(armor.events.close)
        with mock.patch.dict(sys.modules, {"agents": None}), self.assertRaisesRegex(
            ImportError, r"-e '\.\[openai-agents\]'"
        ):
            adapter.wrap(armor, [])


if __name__ == "__main__":
    unittest.main()
