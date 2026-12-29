"""ADAPT-013: one scripted agent and one ledger for every framework adapter."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import Armor

ARGUMENTS = {"order_id": "order-1", "amount": 50}
FINAL = "I refunded 50 for order-1."


class Ledger:
    def __init__(self) -> None:
        self.refunds: list[dict[str, Any]] = []

    def create_refund(self, order_id: str, amount: int) -> dict[str, Any]:
        """Refund one order."""
        value = {"refund_id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount}
        self.refunds.append(value)
        return dict(value)

    async def async_refund(self, order_id: str, amount: int) -> dict[str, Any]:
        """Refund one order."""
        return self.create_refund(order_id, amount)

    def read_back(self, identity: dict[str, Any]) -> list[FoundEffect]:
        return [
            FoundEffect(value["refund_id"], dict(value), dict(value))
            for value in self.refunds
            if value["order_id"] == identity["order_id"]
        ]

    def declaration(self) -> dict[str, Any]:
        return {
            "side_effect": "irreversible",
            "identity_fields": "order_id",
            "content_fields": "amount",
            "effect_id_field": "refund_id",
            "read_back": self.read_back,
            "timeout_ms": 5_000,
            "not_applicable": dict.fromkeys(("auth", "pagination", "rate_limits"), "A synthetic local ledger."),
        }


@dataclass(frozen=True)
class Call:
    id: str
    tool: str
    arguments: dict[str, Any]


class ScriptedAgent:
    """The same turns pass through each framework's real tool dispatch interface."""

    def __init__(self, driver: Any, run: Any, tools: dict[str, Any], turns: list[list[Call]]) -> None:
        self.driver, self.run, self.tools, self.turns = driver, run, tools, turns
        self.outputs: dict[str, Any] = {}

    async def execute(self) -> Any:
        async def invoke(call: Call) -> None:
            try:
                self.outputs[call.id] = await self.driver.invoke(self.run, self.tools[call.tool], call)
            except Exception as exc:
                self.outputs[call.id] = exc

        for turn in self.turns:
            await asyncio.gather(*(invoke(call) for call in turn))
        return self.driver.result(FINAL)


class LangGraphDriver:
    def __init__(self) -> None:
        from plotarmor.adapters import langgraph

        self.adapter = langgraph

    def make(self, function: Any, name: str) -> Any:
        from langchain_core.tools import tool

        return tool(name)(function)

    async def invoke(self, run: Any, tool: Any, call: Call) -> Any:
        from langchain_core.messages import AIMessage
        from langgraph.graph import END, START, MessagesState, StateGraph
        from langgraph.prebuilt import ToolNode

        message = AIMessage(content="", tool_calls=[{
            "id": call.id, "name": tool.name, "args": call.arguments, "type": "tool_call",
        }])
        graph = StateGraph(MessagesState)
        graph.add_node("tools", ToolNode([tool], handle_tool_errors=False))
        graph.add_edge(START, "tools")
        graph.add_edge("tools", END)
        result = await graph.compile().ainvoke({"messages": [message]})
        content = result["messages"][-1].content
        try:
            return json.loads(content)
        except (ValueError, TypeError):
            return content

    def result(self, text: str) -> Any:
        from langchain_core.messages import AIMessage

        return {"messages": [AIMessage(
            content=text,
            usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            response_metadata={"model_name": "scripted"},
        )]}


class OpenAIAgentsDriver:
    def __init__(self) -> None:
        from agents import set_tracing_disabled

        from plotarmor.adapters import openai_agents

        set_tracing_disabled(True)
        self.adapter = openai_agents

    def make(self, function: Any, name: str) -> Any:
        from agents import function_tool

        return function_tool(function, name_override=name, failure_error_function=None)

    async def invoke(self, run: Any, tool: Any, call: Call) -> Any:
        from agents.tool_context import ToolContext
        from agents.usage import Usage

        arguments = json.dumps(call.arguments)
        context = ToolContext(
            context=None, usage=Usage(), tool_name=tool.name, tool_call_id=call.id, tool_arguments=arguments,
        )
        return await tool.on_invoke_tool(context, arguments)

    def result(self, text: str) -> Any:
        from agents.usage import Usage

        return SimpleNamespace(
            final_output=text,
            context_wrapper=SimpleNamespace(usage=Usage(input_tokens=10, output_tokens=2, total_tokens=12)),
        )


class AnthropicDriver:
    def __init__(self) -> None:
        from plotarmor.adapters import anthropic

        self.adapter = anthropic

    def make(self, function: Any, name: str) -> Any:
        from anthropic import beta_async_tool, beta_tool

        decorator = beta_async_tool if asyncio.iscoroutinefunction(function) else beta_tool
        return decorator(function, name=name)

    async def invoke(self, run: Any, tool: Any, call: Call) -> Any:
        return await self.adapter.acall(run, tool, {"id": call.id, "input": call.arguments})

    def result(self, text: str) -> Any:
        from anthropic.types import Message

        return Message(
            id="message-final", type="message", role="assistant", model="scripted",
            content=[{"type": "text", "text": text}], stop_reason="end_turn",
            usage={"input_tokens": 10, "output_tokens": 2},
        )


class CrewAIDriver:
    def __init__(self) -> None:
        import os

        with mock.patch.dict(os.environ, {"CREWAI_DISABLE_TELEMETRY": "true"}):
            import crewai.tools  # noqa: F401

        from plotarmor.adapters import crewai

        self.adapter = crewai

    def make(self, function: Any, name: str) -> Any:
        from crewai.tools import tool

        return tool(name)(function)

    async def invoke(self, run: Any, tool: Any, call: Call) -> Any:
        with run.calling(call.id):
            return await tool.to_structured_tool().ainvoke(call.arguments)

    def result(self, text: str) -> Any:
        from crewai.lite_agent_output import LiteAgentOutput

        return LiteAgentOutput(
            raw=text, agent_role="support", usage_metrics={"prompt_tokens": 10, "completion_tokens": 2},
        )


class AutoGenDriver:
    def __init__(self) -> None:
        from plotarmor.adapters import autogen

        self.adapter = autogen

    def make(self, function: Any, name: str) -> Any:
        from autogen_core.tools import FunctionTool

        return FunctionTool(function, name=name, description=function.__doc__ or name)

    async def invoke(self, run: Any, tool: Any, call: Call) -> Any:
        from autogen_core import CancellationToken

        return await tool.run_json(call.arguments, CancellationToken(), call_id=call.id)

    def result(self, text: str) -> Any:
        from autogen_agentchat.base import TaskResult
        from autogen_agentchat.messages import TextMessage
        from autogen_core.models import RequestUsage

        return TaskResult(messages=[TextMessage(
            content=text, source="support", models_usage=RequestUsage(prompt_tokens=10, completion_tokens=2),
        )])


class AdapterContract:
    driver_type: Any

    def setUp(self) -> None:
        network = mock.patch("socket.socket.connect", side_effect=AssertionError("This test must not use a network"))
        network.start()
        self.addCleanup(network.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.driver = self.driver_type()

    def armor(self, mode: str = "observe") -> Armor:
        settings: dict[str, Any] = {}
        if mode == "guard":
            from plotarmor.shield import SqliteActionStore

            actions = SqliteActionStore(self.folder / f"claims-{len(self._cleanups)}.db")
            self.addCleanup(actions.close)
            settings["actions"] = actions
        armor = Armor.local("scripted-support", mode=mode, folder=self.folder / f"{mode}-{len(self._cleanups)}", **settings)
        self.addCleanup(armor.events.close)
        return armor

    def tools(self, armor: Armor, ledger: Ledger, async_: bool = False) -> dict[str, Any]:
        function = ledger.async_refund if async_ else ledger.create_refund
        tool = self.driver.make(function, "create_refund")
        return {"create_refund": self.driver.adapter.wrap(
            armor, [tool], declare={"create_refund": ledger.declaration()},
        )[0]}

    def assert_pairs(self, armor: Armor, run: Any, expected: dict[str, str]) -> list[Any]:
        events = armor.read(run.id)
        self.assertEqual({event.run_id for event in events}, {run.id})
        calls = {event.body.call_id: event.body for event in events if event.body.kind == "tool_call"}
        results = {event.body.call_id: event.body for event in events if event.body.kind == "tool_result"}
        self.assertEqual(len(calls), sum(event.body.kind == "tool_call" for event in events))
        self.assertEqual(len(results), sum(event.body.kind == "tool_result" for event in events))
        self.assertEqual(set(calls), set(results))
        self.assertEqual(len(calls), len(expected))
        self.assertEqual({body.model_call_id: body.tool for body in calls.values()}, expected)
        return events

    def test_lost_answer_retry_and_usage_have_the_same_contract(self) -> None:
        for async_ in (False, True):
            for mode, count in (("observe", 2), ("guard", 1)):
                with self.subTest(async_=async_, mode=mode):
                    armor = self.armor(mode)
                    ledger = Ledger()
                    tools = self.tools(armor, ledger, async_)
                    with armor.run(
                        requests=[{"tool": "create_refund", "fields": ARGUMENTS}],
                        faults={"create_refund": "timeout_after_effect"},
                    ) as run:
                        agent = ScriptedAgent(self.driver, run, tools, [
                            [Call("lost", "create_refund", ARGUMENTS)],
                            [Call("retry", "create_refund", ARGUMENTS)],
                        ])
                        result = asyncio.run(agent.execute())
                        self.driver.adapter.record(run, result, model="scripted")
                    self.assertEqual(len(ledger.refunds), count)
                    self.assertIsInstance(agent.outputs["lost"], TimeoutError)
                    output = agent.outputs["retry"]
                    self.assertNotIsInstance(output, BaseException)
                    self.assertEqual(output["refund_id"], f"refund-{count}")
                    events = self.assert_pairs(armor, run, {"lost": "create_refund", "retry": "create_refund"})
                    statuses = [event.body.status.value for event in events if event.body.kind == "tool_result"]
                    self.assertEqual(statuses, ["timeout", "ok"])
                    messages = [event.body for event in events if event.body.kind == "message" and event.body.final]
                    self.assertEqual([body.content.value for body in messages], [FINAL])
                    usage = [event.body for event in events if event.body.kind == "model_usage"]
                    self.assertEqual([(body.model, body.input_tokens, body.output_tokens) for body in usage], [
                        ("scripted", 10, 2),
                    ])
                    calls = [event.body for event in events if event.body.kind == "tool_call"]
                    self.assertEqual([body.arguments.value for body in calls], [ARGUMENTS, ARGUMENTS])

    def test_error_records_the_same_failure(self) -> None:
        boom = LookupError("the synthetic ledger is closed")

        def fail(order_id: str) -> str:
            """Fail like a closed ledger."""
            raise boom

        armor = self.armor()
        tools = self.driver.adapter.wrap(armor, [self.driver.make(fail, "fail")])
        with armor.run() as run:
            agent = ScriptedAgent(self.driver, run, {"fail": tools[0]}, [[Call("failure", "fail", {"order_id": "order-1"})]])
            asyncio.run(agent.execute())
        self.assertIs(agent.outputs["failure"], boom)
        events = self.assert_pairs(armor, run, {"failure": "fail"})
        result = next(event.body for event in events if event.body.kind == "tool_result")
        self.assertEqual(result.status.value, "error")
        self.assertEqual(result.error.code, "LookupError")
        self.assertIn("synthetic ledger is closed", result.error.message)

    def test_parallel_calls_and_helper_agent_keep_the_run_and_call_ids(self) -> None:
        armor = self.armor()
        arrived: set[str] = set()
        both = asyncio.Event()

        async def lookup(order_id: str) -> dict[str, Any]:
            """Look up an order after both parallel calls start."""
            arrived.add(order_id)
            if len(arrived) == 2:
                both.set()
            await both.wait()
            return {"order_id": order_id, "paid": True}

        tool = self.driver.adapter.wrap(armor, self.driver.make(lookup, "lookup"))
        with armor.run() as run:
            async def helper(order_id: str) -> str:
                """Ask a helper agent to look up an order."""
                child = ScriptedAgent(self.driver, run, {"lookup": tool}, [
                    [Call("child", "lookup", {"order_id": order_id})],
                ])
                await child.execute()
                return child.outputs["child"]["order_id"]

            helper_tool = self.driver.adapter.wrap(armor, self.driver.make(helper, "helper"))
            agent = ScriptedAgent(self.driver, run, {"lookup": tool, "helper": helper_tool}, [
                [Call("parallel-a", "lookup", {"order_id": "order-a"}), Call("parallel-b", "lookup", {"order_id": "order-b"})],
                [Call("delegate", "helper", {"order_id": "order-child"})],
            ])
            asyncio.run(agent.execute())
        self.assertEqual(agent.outputs["parallel-a"], {"order_id": "order-a", "paid": True})
        self.assertEqual(agent.outputs["parallel-b"], {"order_id": "order-b", "paid": True})
        self.assertEqual(agent.outputs["delegate"], "order-child")
        events = self.assert_pairs(armor, run, {
            "parallel-a": "lookup", "parallel-b": "lookup", "delegate": "helper", "child": "lookup",
        })
        kinds = [event.body.kind for event in events]
        self.assertLess(kinds.index("tool_call", kinds.index("tool_call") + 1), kinds.index("tool_result"))

    def test_parallel_runs_do_not_share_tenant_evidence(self) -> None:
        arrived: set[str] = set()
        both = asyncio.Event()
        armors = {}
        tools = {}
        for tenant in ("tenant-a", "tenant-b"):
            armor = Armor.local(
                "scripted-support", folder=self.folder / tenant, events=self.folder / "shared-events.db",
                organization=tenant, project="synthetic-support",
            )
            self.addCleanup(armor.events.close)
            armors[tenant] = armor

            async def lookup(order_id: str) -> str:
                """Look up one synthetic tenant order."""
                arrived.add(order_id)
                if len(arrived) == 2:
                    both.set()
                await both.wait()
                return order_id

            tools[tenant] = self.driver.adapter.wrap(armor, self.driver.make(lookup, "lookup"))

        async def execute(tenant: str) -> Any:
            armor = armors[tenant]
            with armor.run() as run:
                agent = ScriptedAgent(self.driver, run, {"lookup": tools[tenant]}, [
                    [Call(tenant, "lookup", {"order_id": tenant})],
                ])
                await agent.execute()
                self.assertEqual(agent.outputs[tenant], tenant)
            return run

        async def parallel() -> Any:
            return await asyncio.gather(execute("tenant-a"), execute("tenant-b"))

        runs = asyncio.run(parallel())
        for tenant, other, run, other_run in (
            ("tenant-a", "tenant-b", runs[0], runs[1]),
            ("tenant-b", "tenant-a", runs[1], runs[0]),
        ):
            events = self.assert_pairs(armors[tenant], run, {tenant: "lookup"})
            self.assertEqual({event.org_id for event in events}, {tenant})
            self.assertEqual({event.project_id for event in events}, {"synthetic-support"})
            self.assertEqual(armors[tenant].read(other_run.id), [])
            self.assertEqual(armors[other].read(run.id), [])

    def test_an_unawaited_agent_is_not_recorded_as_a_success(self) -> None:
        armor = self.armor()
        with armor.run() as run:
            agent = ScriptedAgent(self.driver, run, {}, [])
            with self.assertRaisesRegex(TypeError, "Await.*first"):
                self.driver.adapter.record(run, agent.execute(), model="scripted")
        events = armor.read(run.id)
        self.assertFalse(any(event.body.kind in ("message", "model_usage", "tool_call") for event in events))


@unittest.skipUnless(importlib.util.find_spec("langgraph"), "the langgraph extra is not installed")
class LangGraphContract(AdapterContract, unittest.TestCase):
    driver_type = LangGraphDriver


@unittest.skipUnless(importlib.util.find_spec("agents"), "the openai-agents extra is not installed")
class OpenAIAgentsContract(AdapterContract, unittest.TestCase):
    driver_type = OpenAIAgentsDriver


@unittest.skipUnless(importlib.util.find_spec("anthropic"), "the anthropic extra is not installed")
class AnthropicContract(AdapterContract, unittest.TestCase):
    driver_type = AnthropicDriver
