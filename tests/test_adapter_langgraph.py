"""ADAPT-001: the LangGraph and LangChain adapter, its example, and its failure paths."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.adapters import langgraph as adapter
from plotarmor.contract import Verdict
from plotarmor.runtime import Armor

try:
    import langchain_core  # noqa: F401
    import langgraph  # noqa: F401

    HAS_LANGGRAPH = True
except ImportError:
    HAS_LANGGRAPH = False

ROOT = Path(__file__).parents[1]
EXAMPLE_PATH = ROOT / "examples" / "langgraph" / "example.py"


def _load_example() -> Any:
    spec = importlib.util.spec_from_file_location("examples_langgraph_example", EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EXAMPLE = _load_example() if HAS_LANGGRAPH else None


@unittest.skipUnless(HAS_LANGGRAPH, "the langgraph extra is not installed")
class LangGraphAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.armor = Armor.local("test-agent", folder=self.folder)

    def test_wrap_keeps_name_description_and_schema(self) -> None:
        from langchain_core.tools import tool

        @tool
        def lookup_order(order_id: str, full: bool = False) -> dict[str, Any]:
            """Look up one order."""
            return {"order_id": order_id, "full": full}

        wrapped = adapter.wrap(self.armor, [lookup_order])[0]
        self.assertEqual(wrapped.name, lookup_order.name)
        self.assertEqual(wrapped.description, lookup_order.description)
        self.assertEqual(wrapped.args, lookup_order.args)
        self.assertEqual(
            wrapped.tool_call_schema.model_json_schema(),
            lookup_order.tool_call_schema.model_json_schema(),
        )
        self.assertEqual(adapter.wrap(self.armor, {"lookup_order": lookup_order})["lookup_order"].name, "lookup_order")

    def test_native_name_preserves_the_previous_tool_digest(self) -> None:
        from langchain_core.tools import tool

        @tool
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


        for async_ in (False, True):
            for mode, refunds, verdict in (("observe", 2, Verdict.BLOCK), ("guard", 1, Verdict.PASS)):
                with self.subTest(mode=mode, async_=async_):
                    result = EXAMPLE.run(mode, async_=async_)
                    self.assertEqual(len(result["refunds"]), refunds)
                    self.assertEqual(result["final"], "I refunded 50 for order-100.")
                    self.assertIs(result["report"].verdict, verdict)
                    calls = [event.body for event in result["events"] if event.body.kind == "tool_call"]
                    self.assertEqual([call.model_call_id for call in calls], ["call-1", "call-2"])
                    self.assertEqual({event.run_id for event in result["events"]}, {result["run_id"]})
                    outputs = [
                        message
                        for message in result["messages"]
                        if type(message).__name__ == "ToolMessage" and message.tool_call_id == "call-2"
                    ]
                    self.assertEqual(len(outputs), 1)
                    self.assertEqual(outputs[0].status, "success")
                    self.assertEqual(json.loads(outputs[0].content)["refund_id"], f"refund-{refunds}")

    def test_result_and_exception_reach_the_framework_unchanged(self) -> None:
        from langchain_core.tools import tool

        value = {"order_id": "order-1", "paid": True}
        boom = LookupError("the ledger is closed")

        @tool
        def paid(order_id: str) -> dict[str, Any]:
            """Is the order paid?"""
            return value

        @tool
        def fail(order_id: str) -> dict[str, Any]:
            """Fail like a broken ledger."""
            raise boom

        @tool
        async def apaid(order_id: str) -> dict[str, Any]:
            """Is the order paid?"""
            return value

        @tool
        async def afail(order_id: str) -> dict[str, Any]:
            """Fail like a broken ledger."""
            raise boom

        tools = adapter.wrap(self.armor, [paid, fail, apaid, afail])
        with self.armor.run() as run:
            self.assertIs(tools[0].invoke({"order_id": "order-1"}), value)
            with self.assertRaises(LookupError) as caught:
                tools[1].invoke({"order_id": "order-1"})
            self.assertIs(caught.exception, boom)
            self.assertIs(asyncio.run(tools[2].ainvoke({"order_id": "order-1"})), value)
            with self.assertRaises(LookupError) as caught_async:
                asyncio.run(tools[3].ainvoke({"order_id": "order-1"}))
            self.assertIs(caught_async.exception, boom)
        self.assertEqual({event.run_id for event in self.armor.read(run.id)}, {run.id})

    def test_parallel_tool_calls_stay_in_the_same_run(self) -> None:
        from langchain_core.messages import AIMessage, HumanMessage
        from langchain_core.tools import tool

        for async_ in (False, True):
            with self.subTest(async_=async_):
                ledger = EXAMPLE.Ledger()

                @tool
                def look_up_order(order_id: str) -> dict[str, Any]:
                    """Look up one order."""
                    return {"order_id": order_id, "paid": True}

                armor = Armor.local("parallel-agent", folder=self.folder / f"parallel-{async_}")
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
                tool_calls = [
                    {
                        "name": "create_refund",
                        "args": {"order_id": "order-100", "amount": 50},
                        "id": "call-a",
                        "type": "tool_call",
                    },
                    {
                        "name": "look_up_order",
                        "args": {"order_id": "order-100"},
                        "id": "call-b",
                        "type": "tool_call",
                    },
                ]
                model = EXAMPLE.ScriptedChatModel(
                    responses=[
                        AIMessage(content="", tool_calls=tool_calls),
                        AIMessage(content="I refunded 50 for order-100."),
                    ]
                )
                graph = EXAMPLE.build_graph(model, wrapped, async_=async_)
                message = [HumanMessage(content="Please refund order-100.")]
                if async_:

                    async def go() -> Any:
                        async with armor.run(task_id="ticket-1", requests=[EXAMPLE.REQUEST]) as run:
                            state = await graph.ainvoke({"messages": message})
                            adapter.record(run, state)
                        return run

                    run = asyncio.run(go())
                else:
                    with armor.run(task_id="ticket-1", requests=[EXAMPLE.REQUEST]) as run:
                        state = graph.invoke({"messages": message})
                        adapter.record(run, state)
                self.assertEqual(len(ledger.refunds), 1)
                events = armor.read(run.id)
                calls = [event.body for event in events if event.body.kind == "tool_call"]
                self.assertEqual({call.tool for call in calls}, {"create_refund", "look_up_order"})
                self.assertEqual({call.model_call_id for call in calls}, {"call-a", "call-b"})
                self.assertEqual({event.run_id for event in events}, {run.id})
                self.assertEqual(len(armor.read(run.id)), len(events))


class LangGraphMissingExtraTest(unittest.TestCase):
    def test_the_error_names_the_extra(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        armor = Armor.local("test-agent", folder=Path(folder.name))
        blocked = {"langchain_core.tools": None, "langchain_core.runnables.config": None}
        with mock.patch.dict(sys.modules, blocked), self.assertRaisesRegex(
            ImportError, r"-e '\.\[langgraph\]'"
        ):
            adapter.wrap(armor, [])


if __name__ == "__main__":
    unittest.main()
