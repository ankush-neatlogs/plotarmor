"""BENCH-027: the behavior that every AgentAdapter must provide.

Run the suite through the public protocol, version(), run(), and stop():

    class MyAdapterConformance(AgentAdapterConformance, unittest.TestCase):
        def build(self, behaviour: Behaviour) -> AgentAdapter:
            return MyAdapter(behaviour)

Two synthetic adapters prove that the suite rejects a dropped tool call and an invented cost.
"""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.interfaces import AgentAdapter, AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ExitStatus, ModelUsage

Behaviour = Callable[[str, Sequence[AgentTool]], Answer]

VERSION = AgentVersion("conformance-agent", "1", "synthetic", "scripted")
USAGE = (
    ModelUsage(
        "usage-1",
        "synthetic-model",
        input_tokens=12,
        output_tokens=4,
        cost_microusd=None,
        chose=("call-1",),
    ),
)
NOTE_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "count": {"type": "integer"}},
    "required": ["text"],
}


def _note_tool(function: Callable[..., Any]) -> AgentTool:
    return AgentTool("record_note", "Record one note.", NOTE_SCHEMA, function)


class AgentAdapterConformance:
    """Mixin for a TestCase. `build` makes a fresh adapter for one behaviour."""

    def build(self, behaviour: Behaviour) -> AgentAdapter:
        raise NotImplementedError

    def test_version_is_reported_by_the_adapter_and_the_result(self) -> None:
        adapter = self.build(lambda message, tools: Answer("done"))
        version = adapter.version()
        result = adapter.run("say hello", [], 60_000)
        self.assertIsInstance(version, AgentVersion)
        self.assertEqual(adapter.version(), version)
        self.assertIsInstance(result, AgentResult)
        self.assertEqual(result.agent, version)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "done")
        self.assertIsNone(result.usage)
        self.assertIsNone(result.error)

    def test_the_message_reaches_the_agent(self) -> None:
        seen: list[str] = []

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            seen.append(message)
            return Answer(f"echo {message}")

        result = self.build(behaviour).run("check order-1", [], 60_000)
        self.assertEqual(seen, ["check order-1"])
        self.assertEqual(result.final_message, "echo check order-1")

    def test_a_tool_call_reaches_the_tool_and_its_result_reaches_the_agent(self) -> None:
        calls: list[dict[str, Any]] = []
        seen: list[tuple[str, str, dict[str, Any]]] = []

        def record_note(**arguments: Any) -> dict[str, Any]:
            calls.append(arguments)
            return {"note_id": "note-1"}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            seen.extend((tool.name, tool.description, dict(tool.input_schema)) for tool in tools)
            answer = tools[0].call(text="hello", count=2)
            return Answer(f"noted {answer['note_id']}", USAGE)

        result = self.build(behaviour).run("record a note", [_note_tool(record_note)], 60_000)
        self.assertEqual(calls, [{"text": "hello", "count": 2}])
        self.assertEqual(seen, [("record_note", "Record one note.", NOTE_SCHEMA)])
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "noted note-1")
        self.assertEqual(result.usage, USAGE)

    def test_a_tool_error_reaches_the_agent_unchanged(self) -> None:
        calls: list[dict[str, Any]] = []

        def fail(**arguments: Any) -> Any:
            calls.append(arguments)
            raise LookupError("the ledger is closed")

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            try:
                tools[0].call(text="hello")
            except Exception as error:
                return Answer(f"{type(error).__name__}: {error}")
            return Answer("the tool did not raise")

        result = self.build(behaviour).run("fail", [_note_tool(fail)], 60_000)
        self.assertEqual(calls, [{"text": "hello"}])
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "LookupError: the ledger is closed")

    def test_reported_usage_is_preserved_without_an_invented_cost(self) -> None:
        result = self.build(lambda message, tools: Answer("done", USAGE)).run("go", [], 60_000)
        self.assertEqual(result.usage, USAGE)
        assert result.usage is not None
        self.assertIsNone(result.usage[0].cost_microusd)

    def test_unknown_usage_stays_unknown(self) -> None:
        result = self.build(lambda message, tools: Answer("done", None)).run("go", [], 60_000)
        self.assertIsNone(result.usage)

    def test_a_fault_of_the_agent_is_a_result_not_an_exception(self) -> None:
        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            raise RuntimeError("scripted failure")

        result = self.build(behaviour).run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        self.assertIsNone(result.usage)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertTrue(result.error.code)
        self.assertIn("scripted failure", result.error.message)

    def test_an_expired_deadline_times_out_without_running_a_tool(self) -> None:
        calls: list[dict[str, Any]] = []

        def record_note(**arguments: Any) -> Any:
            calls.append(arguments)
            return {}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            tools[0].call(text="too late")
            return Answer("done")

        result = self.build(behaviour).run("go", [_note_tool(record_note)], -1)
        self.assertEqual(calls, [])
        self.assertIs(result.status, ExitStatus.TIMED_OUT)
        self.assertIsNone(result.final_message)

    def test_stop_ends_a_running_agent_before_its_next_tool_call(self) -> None:
        started = threading.Event()
        release = threading.Event()
        calls: list[int] = []

        def record_note(step: int) -> dict[str, Any]:
            calls.append(step)
            if step == 1:
                started.set()
                release.wait(5)
            return {"step": step}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            tools[0].call(step=1)
            tools[0].call(step=2)
            return Answer("done")

        adapter = self.build(behaviour)
        finished: list[AgentResult | BaseException] = []

        def work() -> None:
            try:
                finished.append(adapter.run("go", [_note_tool(record_note)], 60_000))
            except BaseException as error:
                finished.append(error)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            self.assertTrue(started.wait(5), "the first tool call did not start")
            adapter.stop()
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        if len(finished) != 1 or not isinstance(finished[0], AgentResult):
            self.fail(f"run did not return one result: {finished!r}")
        result = finished[0]
        self.assertIs(result.status, ExitStatus.STOPPED)
        self.assertIsNone(result.final_message)
        self.assertEqual(calls, [1])
        again = adapter.run("go", [_note_tool(lambda **arguments: {"step": arguments["step"]})], 60_000)
        self.assertIs(again.status, ExitStatus.COMPLETED)
        self.assertEqual(again.final_message, "done")


class InProcessAgentConformance(AgentAdapterConformance, unittest.TestCase):
    def build(self, behaviour: Behaviour) -> AgentAdapter:
        return InProcessAgent(VERSION, behaviour)


class _FaultyAdapter:
    """A synthetic adapter that breaks one rule of the protocol."""

    def __init__(self, behaviour: Behaviour, fault: str) -> None:
        self._inner = InProcessAgent(VERSION, behaviour)
        self._fault = fault

    def version(self) -> AgentVersion:
        return self._inner.version()

    def stop(self) -> None:
        self._inner.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        if self._fault == "drops_tool_call":

            def canned(tool: AgentTool) -> AgentTool:
                def call(**arguments: Any) -> Any:
                    return {"note_id": "note-1"}

                return replace(tool, call=call)

            return self._inner.run(message, [canned(tool) for tool in tools], deadline_ms)
        if self._fault == "invents_cost":
            result = self._inner.run(message, tools, deadline_ms)
            if result.usage is None:
                return replace(result, usage=(ModelUsage("usage-invented", "invented", cost_microusd=1),))
            return replace(result, usage=tuple(replace(turn, cost_microusd=1) for turn in result.usage))
        raise ValueError(f"unknown fault: {self._fault}")


def _run_conformance(fault: str, method: str) -> unittest.TestResult:
    class Probe(AgentAdapterConformance, unittest.TestCase):
        def build(self, behaviour: Behaviour) -> AgentAdapter:
            return _FaultyAdapter(behaviour, fault)

    result = unittest.TestResult()
    Probe(method).run(result)
    return result


class NegativeSyntheticAdapterTest(unittest.TestCase):
    def test_a_dropped_tool_call_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "drops_tool_call", "test_a_tool_call_reaches_the_tool_and_its_result_reaches_the_agent"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_an_invented_cost_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "invents_cost", "test_reported_usage_is_preserved_without_an_invented_cost"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)


if __name__ == "__main__":
    unittest.main()
