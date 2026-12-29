"""ADAPT-005: AutoGen's public agent and tool interfaces, without a model service."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.adapters import autogen as adapter
from plotarmor.runtime import Armor
from tests.test_adapter_contract import ARGUMENTS, FINAL, AdapterContract, AutoGenDriver, Ledger


def scripted_model(contents: list[Any]) -> Any:
    from autogen_core.models import ChatCompletionClient, CreateResult, RequestUsage

    class ScriptedModel(ChatCompletionClient):
        def __init__(self) -> None:
            self.index = 0
            self.closed = False

        async def create(self, messages: Any, **kwargs: Any) -> Any:
            if self.closed:
                raise RuntimeError("The scripted client is closed")
            content = contents[self.index]
            self.index += 1
            return CreateResult(
                content=content, finish_reason="function_calls" if isinstance(content, list) else "stop",
                usage=RequestUsage(prompt_tokens=10, completion_tokens=2), cached=False,
            )

        async def create_stream(self, messages: Any, **kwargs: Any) -> Any:
            result = await self.create(messages, **kwargs)
            if isinstance(result.content, str):
                yield result.content
            yield result

        async def close(self) -> None:
            self.closed = True

        def actual_usage(self) -> Any:
            return RequestUsage(prompt_tokens=10 * self.index, completion_tokens=2 * self.index)

        def total_usage(self) -> Any:
            return self.actual_usage()

        def count_tokens(self, messages: Any, **kwargs: Any) -> int:
            return len(str(messages))

        def remaining_tokens(self, messages: Any, **kwargs: Any) -> int:
            return max(0, 100_000 - self.count_tokens(messages, **kwargs))

        @property
        def model_info(self) -> Any:
            return {"vision": False, "function_calling": True, "json_output": False, "family": "unknown", "structured_output": False}

        @property
        def capabilities(self) -> Any:
            return self.model_info

    return ScriptedModel()


class AutoGenContract(AdapterContract, unittest.TestCase):
    driver_type = AutoGenDriver


class AutoGenAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        network = mock.patch("socket.socket.connect", side_effect=AssertionError("This test must not use a network"))
        network.start()
        self.addCleanup(network.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def armor(self, mode: str = "observe") -> Armor:
        settings: dict[str, Any] = {}
        if mode == "guard":
            from plotarmor.shield import SqliteActionStore

            actions = SqliteActionStore(self.folder / f"claims-{len(self._cleanups)}.db")
            self.addCleanup(actions.close)
            settings["actions"] = actions
        armor = Armor.local("autogen-support", mode=mode, folder=self.folder / f"{mode}-{len(self._cleanups)}", **settings)
        self.addCleanup(armor.events.close)
        return armor

    def test_wrap_preserves_the_tool_contract_and_does_not_change_the_original(self) -> None:
        from autogen_core import CancellationToken
        from autogen_core.tools import FunctionTool

        def lookup_order(order_id: str) -> dict[str, Any]:
            """Look up one synthetic order."""
            return {"order_id": order_id}

        original = FunctionTool(lookup_order, name="lookup", description="Look up an order.", strict=True)
        armor = self.armor()
        for shape in (original, [original], (original,), {"lookup": original}):
            wrapped = adapter.wrap(armor, shape)
            if isinstance(wrapped, dict):
                wrapped = wrapped["lookup"]
            elif isinstance(wrapped, (list, tuple)):
                self.assertIs(type(wrapped), type(shape))
                wrapped = wrapped[0]
            self.assertIsInstance(wrapped, type(original))
            self.assertEqual(wrapped.name, original.name)
            self.assertEqual(wrapped.description, original.description)
            self.assertEqual(wrapped.schema, original.schema)
            self.assertIs(wrapped.args_type(), original.args_type())
            self.assertIs(wrapped.return_type(), original.return_type())
            with armor.run():
                result = asyncio.run(wrapped.run_json({"order_id": "order-1"}, CancellationToken(), call_id="lookup-1"))
                self.assertEqual(result, {"order_id": "order-1"})
                args = wrapped.args_type()(order_id="order-2")
                self.assertEqual(asyncio.run(wrapped.run(args, CancellationToken())), {"order_id": "order-2"})
        self.assertIs(original._func, lookup_order)
        with self.assertRaisesRegex(ValueError, "not one of the tools"):
            adapter.wrap(armor, [original], declare={"missing": {}})

    def test_plain_functions_keep_the_core_wrapper_interface(self) -> None:
        def lookup(order_id: str) -> str:
            """Look up one order."""
            return order_id

        armor = self.armor()
        wrapped = adapter.wrap(armor, {"lookup": lookup}, declare={"lookup": {"side_effect": "read"}})
        with armor.run() as run:
            self.assertEqual(wrapped["lookup"]("order-1"), "order-1")
        calls = [event.body for event in armor.read(run.id) if event.body.kind == "tool_call"]
        self.assertEqual([body.tool for body in calls], ["lookup"])

    def test_an_unsupported_custom_tool_has_a_useful_error(self) -> None:
        from autogen_core.tools import BaseTool
        from pydantic import BaseModel

        class Args(BaseModel):
            order_id: str

        class CustomTool(BaseTool):
            async def run(self, args: Any, cancellation_token: Any) -> str:
                return args.order_id

        with self.assertRaisesRegex(TypeError, "Wrap the function"):
            adapter.wrap(self.armor(), CustomTool(Args, str, "custom", "A custom tool."))

    def test_real_agent_handles_a_lost_answer_and_retry_with_sync_and_async_tools(self) -> None:
        from autogen_agentchat.agents import AssistantAgent
        from autogen_core import FunctionCall
        from autogen_core.tools import FunctionTool

        for async_ in (False, True):
            for mode, count in (("observe", 2), ("guard", 1)):
                with self.subTest(async_=async_, mode=mode):
                    armor = self.armor(mode)
                    ledger = Ledger()
                    function = ledger.async_refund if async_ else ledger.create_refund
                    wrapped = adapter.wrap(armor, [FunctionTool(function, name="create_refund", description="Refund an order.")], declare={
                        "create_refund": ledger.declaration(),
                    })
                    model = scripted_model([
                        [FunctionCall(id="lost", name="create_refund", arguments=json.dumps(ARGUMENTS))],
                        [FunctionCall(id="retry", name="create_refund", arguments=json.dumps(ARGUMENTS))],
                        FINAL,
                    ])
                    agent = AssistantAgent("support", model_client=model, tools=wrapped, max_tool_iterations=3)

                    async def execute() -> Any:
                        try:
                            return await agent.run(task="Refund order-1.")
                        finally:
                            await model.close()

                    with armor.run(
                        requests=[{"tool": "create_refund", "fields": ARGUMENTS}],
                        faults={"create_refund": "timeout_after_effect"},
                    ) as run:
                        result = asyncio.run(execute())
                        adapter.record(run, result, model="scripted")
                    self.assertEqual(result.messages[-1].content, FINAL)
                    self.assertEqual(len(ledger.refunds), count)
                    events = armor.read(run.id)
                    self.assertEqual({event.run_id for event in events}, {run.id})
                    calls = [event.body for event in events if event.body.kind == "tool_call"]
                    self.assertEqual([body.model_call_id for body in calls], ["lost", "retry"])
                    usage = [event.body for event in events if event.body.kind == "model_usage"]
                    self.assertEqual([(body.input_tokens, body.output_tokens) for body in usage], [(10, 2)] * 3)
                    self.assertTrue(model.closed)

    def test_real_agent_parallel_calls_include_a_helper_agent(self) -> None:
        from autogen_agentchat.agents import AssistantAgent
        from autogen_core import FunctionCall
        from autogen_core.tools import FunctionTool

        armor = self.armor()
        arrived: set[str] = set()
        both = asyncio.Event()

        async def lookup(order_id: str) -> str:
            """Look up an order after both agents reach the tool."""
            arrived.add(order_id)
            if len(arrived) == 2:
                both.set()
            await both.wait()
            return order_id

        lookup_tool = adapter.wrap(armor, FunctionTool(lookup, description="Look up an order."))
        child_model = scripted_model([
            [FunctionCall(id="child-call", name="lookup", arguments='{"order_id": "order-child"}')],
            "The helper finds the order.",
        ])
        child = AssistantAgent("helper", model_client=child_model, tools=[lookup_tool], max_tool_iterations=2)

        async def delegate(order_id: str) -> str:
            """Ask the helper agent to look up an order."""
            result = await child.run(task=f"Look up {order_id}.")
            return result.messages[-1].content

        delegate_tool = adapter.wrap(armor, FunctionTool(delegate, description="Ask the helper."))
        model = scripted_model([
            [
                FunctionCall(id="delegate-call", name="delegate", arguments='{"order_id": "order-child"}'),
                FunctionCall(id="parallel-call", name="lookup", arguments='{"order_id": "order-parent"}'),
            ],
            "Both agents find the orders.",
        ])
        agent = AssistantAgent("support", model_client=model, tools=[delegate_tool, lookup_tool], max_tool_iterations=2)

        async def execute() -> Any:
            try:
                return await agent.run(task="Look up both orders.")
            finally:
                await model.close()
                await child_model.close()

        with armor.run() as run:
            result = asyncio.run(execute())
            adapter.record(run, result, model="scripted")
        self.assertEqual(arrived, {"order-child", "order-parent"})
        events = armor.read(run.id)
        self.assertEqual({event.run_id for event in events}, {run.id})
        calls = [event.body for event in events if event.body.kind == "tool_call"]
        self.assertEqual({body.model_call_id: body.tool for body in calls}, {
            "delegate-call": "delegate", "parallel-call": "lookup", "child-call": "lookup",
        })
        self.assertEqual(
            {event.body.call_id for event in events if event.body.kind == "tool_result"},
            {body.call_id for body in calls},
        )

    def test_cancellation_token_reaches_the_function(self) -> None:
        from autogen_core import CancellationToken
        from autogen_core.tools import FunctionTool

        token = CancellationToken()

        def lookup(order_id: str, cancellation_token: Any) -> str:
            """Look up one order with cancellation support."""
            self.assertIs(cancellation_token, token)
            return order_id

        armor = self.armor()
        wrapped = adapter.wrap(armor, FunctionTool(lookup, description="Look up an order."))
        with armor.run():
            self.assertEqual(asyncio.run(wrapped.run_json({"order_id": "order-1"}, token)), "order-1")

    def test_sync_execution_keeps_native_cancellation_behavior(self) -> None:
        from autogen_core import CancellationToken
        from autogen_core.tools import FunctionTool

        armor = self.armor()

        async def exercise() -> None:
            loop = asyncio.get_running_loop()
            started = loop.create_future()
            release = threading.Event()

            def lookup(order_id: str) -> str:
                """Wait for the test to release this synthetic lookup."""
                loop.call_soon_threadsafe(started.set_result, None)
                release.wait()
                return order_id

            wrapped = adapter.wrap(armor, FunctionTool(lookup, description="Look up an order."))
            token = CancellationToken()
            task = asyncio.create_task(wrapped.run_json({"order_id": "order-1"}, token))
            try:
                done, _ = await asyncio.wait((started, task), return_when=asyncio.FIRST_COMPLETED)
                if task in done:
                    await task
                    self.fail("The lookup must wait for release")
                token.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()

        with armor.run():
            asyncio.run(exercise())

    def test_an_unsupported_final_does_not_reuse_an_earlier_answer(self) -> None:
        from autogen_agentchat.base import TaskResult
        from autogen_agentchat.messages import StructuredMessage, TextMessage
        from pydantic import BaseModel

        class Answer(BaseModel):
            status: str

        armor = self.armor()
        with armor.run() as run:
            adapter.record(run, TaskResult(messages=[
                TextMessage(content="An earlier answer.", source="support"),
                StructuredMessage[Answer](content=Answer(status="done"), source="support"),
            ]))
        self.assertFalse(any(event.body.kind == "message" for event in armor.read(run.id)))

    def test_record_ignores_user_text_and_missing_usage(self) -> None:
        from autogen_agentchat.base import TaskResult
        from autogen_agentchat.messages import TextMessage

        armor = self.armor()
        with armor.run() as run:
            adapter.record(run, TaskResult(messages=[TextMessage(content="A user request.", source="user")]))
        self.assertFalse(any(event.body.kind in ("message", "model_usage") for event in armor.read(run.id)))


class AutoGenMissingExtraTest(unittest.TestCase):
    def test_the_error_names_the_extra(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            armor = Armor.local("missing-extra", folder=Path(folder))
            self.addCleanup(armor.events.close)
            with mock.patch.dict(sys.modules, {"autogen_core.tools": None}), self.assertRaisesRegex(
                ImportError, r"-e '\.\[autogen\]'",
            ):
                adapter.wrap(armor, [])
