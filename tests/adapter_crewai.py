"""ADAPT-004: CrewAI's public agent and tool interfaces, without a model service."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.adapters import crewai as adapter
from plotarmor.runtime import Armor
from tests.test_adapter_contract import ARGUMENTS, FINAL, AdapterContract, CrewAIDriver, Ledger


def scripted_model(responses: list[str]) -> Any:
    from crewai.llms.base_llm import BaseLLM

    class ScriptedModel(BaseLLM):
        responses: list[str]
        index: int = 0

        def call(self, messages: Any, **kwargs: Any) -> str:
            self._track_token_usage_internal({"prompt_tokens": 10, "completion_tokens": 2})
            response = self.responses[self.index]
            self.index += 1
            return response

        async def acall(self, messages: Any, **kwargs: Any) -> str:
            return self.call(messages, **kwargs)

    return ScriptedModel(model="scripted", responses=responses)


class CrewAIContract(AdapterContract, unittest.TestCase):
    driver_type = CrewAIDriver


class CrewAIAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        environment = mock.patch.dict(os.environ, {"CREWAI_DISABLE_TELEMETRY": "true"})
        environment.start()
        self.addCleanup(environment.stop)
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
        armor = Armor.local("crewai-support", mode=mode, folder=self.folder / f"{mode}-{len(self._cleanups)}", **settings)
        self.addCleanup(armor.events.close)
        return armor

    def test_wrap_preserves_the_tool_contract_and_does_not_change_the_original(self) -> None:
        from crewai.tools import tool

        @tool("lookup")
        def lookup_order(order_id: str, full: bool = False) -> dict[str, Any]:
            """Look up one synthetic order."""
            return {"order_id": order_id, "full": full}

        original_function = lookup_order.func
        lookup_order.result_as_answer = True
        lookup_order.max_usage_count = 2
        armor = self.armor()
        for shape in (lookup_order, [lookup_order], (lookup_order,), {"lookup": lookup_order}):
            wrapped = adapter.wrap(armor, shape)
            if isinstance(wrapped, dict):
                wrapped = wrapped["lookup"]
            elif isinstance(wrapped, (list, tuple)):
                self.assertIs(type(wrapped), type(shape))
                wrapped = wrapped[0]
            self.assertIsInstance(wrapped, type(lookup_order))
            self.assertEqual(wrapped.name, lookup_order.name)
            self.assertEqual(wrapped.description, lookup_order.description)
            self.assertEqual(wrapped.args_schema.model_json_schema(), lookup_order.args_schema.model_json_schema())
            self.assertEqual(wrapped.result_schema, lookup_order.result_schema)
            self.assertIs(wrapped.result_as_answer, True)
            self.assertEqual(wrapped.max_usage_count, 2)
            with armor.run():
                self.assertEqual(wrapped.run(order_id="order-1"), {"order_id": "order-1", "full": False})
        self.assertIs(lookup_order.func, original_function)
        self.assertEqual(lookup_order.current_usage_count, 0)
        with self.assertRaisesRegex(ValueError, "not one of the tools"):
            adapter.wrap(armor, [lookup_order], declare={"missing": {}})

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
        from crewai.tools import BaseTool

        class CustomTool(BaseTool):
            name: str = "custom"
            description: str = "A tool without a function attribute."

            def _run(self, order_id: str) -> str:
                return order_id

        with self.assertRaisesRegex(TypeError, "Wrap the function"):
            adapter.wrap(self.armor(), CustomTool())

    def test_real_agent_handles_a_lost_answer_and_retry_sync_and_async(self) -> None:
        from crewai import Agent
        from crewai.tools import tool

        for async_ in (False, True):
            for mode, count in (("observe", 2), ("guard", 1)):
                with self.subTest(async_=async_, mode=mode):
                    armor = self.armor(mode)
                    ledger = Ledger()
                    function = ledger.async_refund if async_ else ledger.create_refund
                    wrapped = adapter.wrap(armor, [tool("create_refund")(function)], declare={
                        "create_refund": ledger.declaration(),
                    })
                    action = 'Action: create_refund\nAction Input: {"order_id": "order-1", "amount": 50}'
                    model = scripted_model([action, action, f"Final Answer: {FINAL}"])
                    agent = Agent(
                        role="support", goal="Refund a synthetic order", backstory="A scripted test agent.",
                        llm=model, tools=wrapped, verbose=False, cache=False, max_iter=8,
                    )
                    with armor.run(
                        requests=[{"tool": "create_refund", "fields": ARGUMENTS}],
                        faults={"create_refund": "timeout_after_effect"},
                    ) as run:
                        if async_:
                            result = asyncio.run(agent.kickoff_async("Refund order-1."))
                        else:
                            result = agent.kickoff("Refund order-1.")
                        adapter.record(run, result, model="scripted")
                    self.assertEqual(result.raw, FINAL)
                    self.assertEqual(len(ledger.refunds), count)
                    events = armor.read(run.id)
                    self.assertEqual({event.run_id for event in events}, {run.id})
                    calls = [event.body for event in events if event.body.kind == "tool_call"]
                    self.assertEqual(len(calls), 2)
                    self.assertEqual([body.model_call_id for body in calls], [None, None])
                    self.assertEqual(len({body.call_id for body in calls}), 2)
                    usage = [event.body for event in events if event.body.kind == "model_usage"]
                    self.assertEqual([(body.input_tokens, body.output_tokens) for body in usage], [(30, 6)])

    def test_record_accepts_crew_output_and_does_not_invent_missing_usage(self) -> None:
        from crewai.crews.crew_output import CrewOutput
        from crewai.lite_agent_output import LiteAgentOutput
        from crewai.types.usage_metrics import UsageMetrics

        armor = self.armor()
        with armor.run() as run:
            adapter.record(run, CrewOutput(raw="Done.", token_usage=UsageMetrics(prompt_tokens=7, completion_tokens=3)))
            adapter.record(run, LiteAgentOutput(raw="Done.", agent_role="support", usage_metrics=None))
        usage = [event.body for event in armor.read(run.id) if event.body.kind == "model_usage"]
        self.assertEqual(len(usage), 1)
        self.assertEqual((usage[0].model, usage[0].input_tokens, usage[0].output_tokens), ("unknown", 7, 3))


class CrewAIMissingExtraTest(unittest.TestCase):
    def test_the_error_names_the_extra(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            armor = Armor.local("missing-extra", folder=Path(folder))
            self.addCleanup(armor.events.close)
            with mock.patch.dict(sys.modules, {"crewai.tools": None}), self.assertRaisesRegex(
                ImportError, r"-e '\.\[crewai\]'",
            ):
                adapter.wrap(armor, [])
