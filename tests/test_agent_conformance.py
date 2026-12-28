"""BENCH-027: the behavior that every AgentAdapter must provide.

Run the suite through the public protocol, version(), run(), and stop():

    class MyAdapterConformance(AgentAdapterConformance, unittest.TestCase):
        def build(self, behaviour: Behaviour) -> AgentAdapter:
            return MyAdapter(behaviour)

The suite checks observable results, so an adapter may run callbacks in another process.
Synthetic adapters prove that it accepts process isolation and schema checks, and rejects a
dropped tool call, an invented cost, and an ignored stop.
"""

from __future__ import annotations

import json
import multiprocessing
import tempfile
import threading
import unittest
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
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
        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            return Answer(f"echo {message}")

        result = self.build(behaviour).run("check order-1", [], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "echo check order-1")

    def test_a_tool_call_reaches_the_tool_and_its_result_reaches_the_agent(self) -> None:
        def record_note(**arguments: Any) -> dict[str, Any]:
            return {"note_id": f"note-{arguments['text']}-{arguments['count']}"}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            tool = tools[0]
            schema = json.dumps(dict(tool.input_schema), sort_keys=True, separators=(",", ":"))
            answer = tool.call(text="hello", count=2)
            return Answer(f"{tool.name}|{tool.description}|{schema}|{answer['note_id']}", USAGE)

        result = self.build(behaviour).run("record a note", [_note_tool(record_note)], 60_000)
        schema = json.dumps(NOTE_SCHEMA, sort_keys=True, separators=(",", ":"))
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, f"record_note|Record one note.|{schema}|note-hello-2")
        self.assertEqual(result.usage, USAGE)

    def test_each_tool_call_reaches_the_tool_with_its_own_result(self) -> None:
        def record_note(**arguments: Any) -> dict[str, Any]:
            return {"note_id": f"note-{arguments['text']}-{arguments['count']}"}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            first = tools[0].call(text="first", count=1)
            second = tools[0].call(text="second", count=2)
            return Answer(f"{first['note_id']} then {second['note_id']}", USAGE)

        result = self.build(behaviour).run("record two notes", [_note_tool(record_note)], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "note-first-1 then note-second-2")
        self.assertEqual(result.usage, USAGE)

    def test_a_tool_error_reaches_the_agent_unchanged(self) -> None:
        def fail(**arguments: Any) -> Any:
            raise LookupError("the ledger is closed")

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            try:
                tools[0].call(text="hello")
            except Exception as error:
                return Answer(f"{type(error).__name__}: {error}")
            return Answer("the tool did not raise")

        result = self.build(behaviour).run("fail", [_note_tool(fail)], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "LookupError: the ledger is closed")
        self.assertIsNone(result.usage)
        self.assertIsNone(result.error)

    def test_reported_usage_is_preserved_without_an_invented_cost(self) -> None:
        result = self.build(lambda message, tools: Answer("done", USAGE)).run("go", [], 60_000)
        self.assertEqual(result.usage, USAGE)
        assert result.usage is not None
        self.assertIsNone(result.usage[0].cost_microusd)

    def test_unknown_usage_stays_unknown(self) -> None:
        def record_note(**arguments: Any) -> dict[str, Any]:
            return {"note_id": "note-1"}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            for tool in tools:
                tool.call(text="hello")
            return Answer("done", None)

        without_tools = self.build(behaviour).run("go", [], 60_000)
        self.assertIsNone(without_tools.usage)
        with_tool = self.build(behaviour).run("go", [_note_tool(record_note)], 60_000)
        self.assertIs(with_tool.status, ExitStatus.COMPLETED)
        self.assertEqual(with_tool.final_message, "done")
        self.assertIsNone(with_tool.usage)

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
        def record_note(**arguments: Any) -> dict[str, Any]:
            return {"ran": arguments["text"]}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            answer = tools[0].call(text="too late")
            return Answer(f"tool ran: {answer['ran']}")

        result = self.build(behaviour).run("go", [_note_tool(record_note)], -1)
        self.assertIs(result.status, ExitStatus.TIMED_OUT)
        self.assertIsNone(result.final_message)

    def test_stop_ends_a_running_agent_before_its_next_tool_call(self) -> None:
        context = multiprocessing.get_context("fork")
        started = context.Event()
        release = context.Event()
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory) / "calls.txt"

            def record_note(**arguments: Any) -> dict[str, Any]:
                with calls.open("a", encoding="utf-8") as handle:
                    handle.write(f"{arguments['text']}\n")
                if arguments["text"] == "first":
                    started.set()
                    release.wait()
                return {"text": arguments["text"]}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                first = tools[0].call(text="first")
                second = tools[0].call(text="second")
                return Answer(f"{first['text']}+{second['text']}")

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
                started.wait()
                adapter.stop()
            finally:
                release.set()
                worker.join()
            self.assertFalse(worker.is_alive())
            if len(finished) != 1 or not isinstance(finished[0], AgentResult):
                self.fail(f"run did not return one result: {finished!r}")
            result = finished[0]
            self.assertIs(result.status, ExitStatus.STOPPED)
            self.assertIsNone(result.final_message)
            self.assertIsNone(result.usage)
            self.assertEqual(calls.read_text(encoding="utf-8").splitlines(), ["first"])

            def plain_note(**arguments: Any) -> dict[str, Any]:
                return {"text": arguments["text"]}

            again = adapter.run("go", [_note_tool(plain_note)], 60_000)
            self.assertIs(again.status, ExitStatus.COMPLETED)
            self.assertEqual(again.final_message, "first+second")
            self.assertIsNone(again.usage)


class InProcessAgentConformance(AgentAdapterConformance, unittest.TestCase):
    def build(self, behaviour: Behaviour) -> AgentAdapter:
        return InProcessAgent(VERSION, behaviour)


class _ProcessIsolatedAdapter:
    """Runs the callback and its tools in a child process; only the result crosses the boundary."""

    def __init__(self, behaviour: Behaviour) -> None:
        self._behaviour = behaviour
        self._stopping: tuple[Any, Any] | None = None

    def version(self) -> AgentVersion:
        return VERSION

    def stop(self) -> None:
        if self._stopping is not None:
            stop, stopped = self._stopping
            stop.set()
            stopped.wait()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        context = multiprocessing.get_context("fork")
        stop, stopped = context.Event(), context.Event()
        receive, send = context.Pipe(duplex=False)

        def child() -> None:
            receive.close()
            inner = InProcessAgent(VERSION, self._behaviour)

            def check_stop() -> None:
                stop.wait()
                inner.stop()
                stopped.set()

            threading.Thread(target=check_stop, daemon=True).start()
            result = inner.run(message, tools, deadline_ms)
            send.send(result)
            send.close()

        self._stopping = (stop, stopped)
        process = context.Process(target=child)
        process.start()
        send.close()
        try:
            result: AgentResult = receive.recv()
        finally:
            receive.close()
            process.join()
            self._stopping = None
        return result


class ProcessIsolatedAgentConformance(AgentAdapterConformance, unittest.TestCase):
    def build(self, behaviour: Behaviour) -> AgentAdapter:
        return _ProcessIsolatedAdapter(behaviour)


class _SchemaEnforcingAdapter:
    """Rejects a tool call that misses a required field of the tool's input schema."""

    def __init__(self, behaviour: Behaviour) -> None:
        self._inner = InProcessAgent(VERSION, behaviour)

    def version(self) -> AgentVersion:
        return self._inner.version()

    def stop(self) -> None:
        self._inner.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        def enforced(tool: AgentTool) -> AgentTool:
            def call(**arguments: Any) -> Any:
                required = tool.input_schema.get("required", ())
                missing = [name for name in required if name not in arguments]
                if missing:
                    raise ValueError(f"missing required arguments: {', '.join(missing)}")
                return tool.call(**arguments)

            return replace(tool, call=call)

        return self._inner.run(message, [enforced(tool) for tool in tools], deadline_ms)


class SchemaEnforcingAgentConformance(AgentAdapterConformance, unittest.TestCase):
    def build(self, behaviour: Behaviour) -> AgentAdapter:
        return _SchemaEnforcingAdapter(behaviour)


class _FaultyAdapter:
    """A synthetic adapter that breaks one rule of the protocol."""

    def __init__(self, behaviour: Behaviour, fault: str) -> None:
        self._inner = InProcessAgent(VERSION, behaviour)
        self._fault = fault
        self._cache: dict[str, Any] = {}

    def version(self) -> AgentVersion:
        return self._inner.version()

    def stop(self) -> None:
        if self._fault != "ignores_stop":
            self._inner.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        if self._fault == "drops_tool_call":

            def canned(tool: AgentTool) -> AgentTool:
                def call(**arguments: Any) -> Any:
                    return {"note_id": "note-1"}

                return replace(tool, call=call)

            return self._inner.run(message, [canned(tool) for tool in tools], deadline_ms)
        if self._fault == "caches_tool_calls":

            def cached(tool: AgentTool) -> AgentTool:
                def call(**arguments: Any) -> Any:
                    if tool.name not in self._cache:
                        self._cache[tool.name] = tool.call(**arguments)
                    return self._cache[tool.name]

                return replace(tool, call=call)

            return self._inner.run(message, [cached(tool) for tool in tools], deadline_ms)
        if self._fault == "invents_cost":
            result = self._inner.run(message, tools, deadline_ms)
            if result.usage is None:
                return replace(result, usage=(ModelUsage("usage-invented", "invented", cost_microusd=1),))
            return replace(result, usage=tuple(replace(turn, cost_microusd=1) for turn in result.usage))
        if self._fault == "invents_tool_usage":
            result = self._inner.run(message, tools, deadline_ms)
            if result.status is ExitStatus.COMPLETED and tools and result.usage is None:
                return replace(result, usage=(ModelUsage("usage-invented", "invented", cost_microusd=1),))
            return result
        if self._fault == "ignores_stop":
            return self._inner.run(message, tools, deadline_ms)
        raise ValueError(f"unknown fault: {self._fault}")


def _run_conformance(fault: str, method: str) -> unittest.TestResult:
    class Probe(AgentAdapterConformance, unittest.TestCase):
        def build(self, behaviour: Behaviour) -> AgentAdapter:
            return _FaultyAdapter(behaviour, fault)

    result = unittest.TestResult()
    Probe(method).run(result)
    return result


class SyntheticAdapterControlTest(unittest.TestCase):
    def test_the_process_isolated_control_does_not_share_callback_memory(self) -> None:
        seen: list[str] = []

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            seen.append(message)
            return Answer(f"echo {message}")

        result = _ProcessIsolatedAdapter(behaviour).run("check order-1", [], 60_000)
        self.assertEqual(result.final_message, "echo check order-1")
        self.assertEqual(seen, [])

    def test_the_schema_control_rejects_a_call_without_its_required_field(self) -> None:
        def ignore_arguments(**arguments: Any) -> dict[str, Any]:
            return {"note_id": "note-1"}

        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            try:
                tools[0].call(count=2)
            except Exception as error:
                return Answer(f"{type(error).__name__}: {error}")
            return Answer("the tool ran")

        result = _SchemaEnforcingAdapter(behaviour).run("record", [_note_tool(ignore_arguments)], 60_000)
        self.assertEqual(result.final_message, "ValueError: missing required arguments: text")


class NegativeSyntheticAdapterTest(unittest.TestCase):
    def test_a_dropped_tool_call_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "drops_tool_call", "test_a_tool_call_reaches_the_tool_and_its_result_reaches_the_agent"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_a_cached_tool_call_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "caches_tool_calls", "test_each_tool_call_reaches_the_tool_with_its_own_result"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_an_invented_cost_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "invents_cost", "test_reported_usage_is_preserved_without_an_invented_cost"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_an_invented_tool_cost_fails_the_conformance_suite(self) -> None:
        result = _run_conformance("invents_tool_usage", "test_unknown_usage_stays_unknown")
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_an_ignored_stop_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "ignores_stop", "test_stop_ends_a_running_agent_before_its_next_tool_call"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)


if __name__ == "__main__":
    unittest.main()
