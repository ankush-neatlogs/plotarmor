"""BENCH-027: the behavior that every AgentAdapter must provide.

Run the suite through the public protocol, version(), run(), and stop():

    class MyAdapterConformance(AgentAdapterConformance, unittest.TestCase):
        def build(self, behaviour: Behaviour) -> AgentAdapter:
            return MyAdapter(behaviour)

The suite checks externally observable evidence, so an adapter may run callbacks in another
process. Synthetic adapters prove that it accepts process isolation and schema checks, and rejects
dropped, cached or incomplete tool calls, invented cost or timeout usage, a wrong deadline unit,
and a stop that ignores or blocks.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import tempfile
import threading
import time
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
LIFECYCLE_TIMEOUT_SECONDS = 5.0
# The delayed call waits ten times the deadline, so it stays away from the timer boundary.
SHORT_DEADLINE_MS = 25
DELAYED_CALL_SECONDS = 0.25
LOOKUP_SCHEMA = {
    "type": "object",
    "properties": {"note_id": {"type": "string"}},
    "required": ["note_id"],
}


def _note_tool(function: Callable[..., Any]) -> AgentTool:
    return AgentTool("record_note", "Record one note.", NOTE_SCHEMA, function)


def _lookup_tool(function: Callable[..., Any]) -> AgentTool:
    return AgentTool("lookup_note", "Look up one note.", LOOKUP_SCHEMA, function)


class _CallLog:
    """One unique file for each call, so callers in another process leave independent evidence."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory / "calls"
        self._directory.mkdir()

    def add(self, **details: Any) -> None:
        descriptor, name = tempfile.mkstemp(dir=self._directory, prefix="call-", suffix=".json")
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(details, stream, sort_keys=True)

    def entries(self) -> list[dict[str, Any]]:
        entries = [
            json.loads(path.read_text(encoding="utf-8")) for path in self._directory.glob("call-*.json")
        ]
        return sorted(entries, key=lambda entry: json.dumps(entry, sort_keys=True))


def _mark(path: Path) -> None:
    path.touch()


def _wait_for_mark(path: Path, timeout: float = LIFECYCLE_TIMEOUT_SECONDS) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.01)
    return path.exists()


def _end_process(process: Any) -> None:
    pid = process.pid
    if pid is not None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    process.join(LIFECYCLE_TIMEOUT_SECONDS)
    if process.is_alive():
        process.kill()
        process.join(LIFECYCLE_TIMEOUT_SECONDS)


def _bounded_probe(function: Callable[[], Any], timeout: float = LIFECYCLE_TIMEOUT_SECONDS) -> Any:
    """Run a call in an isolated process group and stop it and its children on timeout or end."""
    context = multiprocessing.get_context("fork")
    receive, send = context.Pipe(duplex=False)

    def child() -> None:
        receive.close()
        try:
            os.setsid()
        except OSError:
            pass
        try:
            send.send(("result", function()))
        except BaseException as error:
            try:
                send.send(("error", f"{type(error).__name__}: {error}"))
            except BaseException:
                pass
        finally:
            send.close()

    process = context.Process(target=child)
    process.start()
    send.close()
    try:
        if not receive.poll(timeout):
            raise AssertionError(f"the adapter probe did not finish within {timeout:g} seconds")
        try:
            kind, value = receive.recv()
        except EOFError as error:
            raise AssertionError("the adapter probe ended without a result") from error
    finally:
        receive.close()
        _end_process(process)
    if kind == "error":
        raise AssertionError(f"the adapter probe raised {value}")
    return value


def _run_adapter(
    adapter: AgentAdapter, message: str, tools: Sequence[AgentTool], deadline_ms: int
) -> AgentResult:
    result = _bounded_probe(lambda: adapter.run(message, tools, deadline_ms))
    if not isinstance(result, AgentResult):
        raise AssertionError(f"run returned {type(result).__name__}, not AgentResult")
    return result


class AgentAdapterConformance:
    """Mixin for a TestCase. `build` makes a fresh adapter for one behaviour."""

    def build(self, behaviour: Behaviour) -> AgentAdapter:
        raise NotImplementedError

    def test_version_is_reported_by_the_adapter_and_the_result(self) -> None:
        adapter = self.build(lambda message, tools: Answer("done"))
        version = _bounded_probe(adapter.version)
        result = _run_adapter(adapter, "say hello", [], 60_000)
        self.assertIsInstance(version, AgentVersion)
        self.assertEqual(_bounded_probe(adapter.version), version)
        self.assertIsInstance(result, AgentResult)
        self.assertEqual(result.agent, version)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "done")
        self.assertIsNone(result.usage)
        self.assertIsNone(result.error)

    def test_the_message_reaches_the_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            messages = _CallLog(Path(directory))

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                messages.add(message=message)
                return Answer(f"echo {message}")

            result = _run_adapter(self.build(behaviour), "check order-1", [], 60_000)
            self.assertIs(result.status, ExitStatus.COMPLETED)
            self.assertEqual(result.final_message, "echo check order-1")
            self.assertEqual(messages.entries(), [{"message": "check order-1"}])

    def test_a_tool_call_reaches_the_tool_and_its_result_reaches_the_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(**arguments)
                return {"note_id": f"note-{arguments['text']}-{arguments['count']}"}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                tool = tools[0]
                schema = json.dumps(dict(tool.input_schema), sort_keys=True, separators=(",", ":"))
                answer = tool.call(text="hello", count=2)
                return Answer(f"{tool.name}|{tool.description}|{schema}|{answer['note_id']}", USAGE)

            result = _run_adapter(self.build(behaviour), "record a note", [_note_tool(record_note)], 60_000)
            schema = json.dumps(NOTE_SCHEMA, sort_keys=True, separators=(",", ":"))
            self.assertIs(result.status, ExitStatus.COMPLETED)
            self.assertEqual(result.final_message, f"record_note|Record one note.|{schema}|note-hello-2")
            self.assertEqual(result.usage, USAGE)
            self.assertEqual(calls.entries(), [{"count": 2, "text": "hello"}])

    def test_every_tool_reaches_the_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(tool="record_note", **arguments)
                return {"note_id": f"note-{arguments['text']}-{arguments['count']}"}

            def lookup_note(**arguments: Any) -> dict[str, Any]:
                calls.add(tool="lookup_note", **arguments)
                return {"found": f"found-{arguments['note_id']}"}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                by_name = {tool.name: tool for tool in tools}
                record = by_name["record_note"]
                lookup = by_name["lookup_note"]
                schema = json.dumps(dict(lookup.input_schema), sort_keys=True, separators=(",", ":"))
                created = record.call(text="note-a", count=3)
                found = lookup.call(note_id=created["note_id"])
                names = "|".join(sorted(by_name))
                return Answer(
                    f"{len(tools)}|{names}|{record.description}|{lookup.description}|{schema}|{found['found']}",
                    USAGE,
                )

            tools = [_note_tool(record_note), _lookup_tool(lookup_note)]
            result = _run_adapter(self.build(behaviour), "use both tools", tools, 60_000)
            schema = json.dumps(LOOKUP_SCHEMA, sort_keys=True, separators=(",", ":"))
            self.assertIs(result.status, ExitStatus.COMPLETED)
            self.assertEqual(
                result.final_message,
                f"2|lookup_note|record_note|Record one note.|Look up one note.|{schema}|found-note-note-a-3",
            )
            self.assertEqual(result.usage, USAGE)
            self.assertEqual(
                calls.entries(),
                [
                    {"count": 3, "text": "note-a", "tool": "record_note"},
                    {"note_id": "note-note-a-3", "tool": "lookup_note"},
                ],
            )

    def test_each_tool_call_reaches_the_tool_with_its_own_result(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(**arguments)
                return {"note_id": f"note-{arguments['text']}-{arguments['count']}"}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                first = tools[0].call(text="first", count=1)
                second = tools[0].call(text="second", count=2)
                return Answer(f"{first['note_id']} then {second['note_id']}", USAGE)

            result = _run_adapter(self.build(behaviour), "record two notes", [_note_tool(record_note)], 60_000)
            self.assertIs(result.status, ExitStatus.COMPLETED)
            self.assertEqual(result.final_message, "note-first-1 then note-second-2")
            self.assertEqual(result.usage, USAGE)
            self.assertEqual(
                calls.entries(),
                [{"count": 1, "text": "first"}, {"count": 2, "text": "second"}],
            )

    def test_an_identical_repeated_tool_call_reaches_the_tool_each_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(**arguments)
                return {"note_id": f"note-{arguments['text']}-{arguments['count']}"}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                first = tools[0].call(text="same", count=1)
                second = tools[0].call(text="same", count=1)
                return Answer(f"{first['note_id']} then {second['note_id']}", USAGE)

            result = _run_adapter(self.build(behaviour), "repeat one note", [_note_tool(record_note)], 60_000)
            self.assertIs(result.status, ExitStatus.COMPLETED)
            self.assertEqual(result.final_message, "note-same-1 then note-same-1")
            self.assertEqual(result.usage, USAGE)
            self.assertEqual(
                calls.entries(),
                [{"count": 1, "text": "same"}, {"count": 1, "text": "same"}],
            )

    def test_a_tool_error_reaches_the_agent_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def fail(**arguments: Any) -> Any:
                calls.add(**arguments)
                raise LookupError("the ledger is closed")

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                try:
                    tools[0].call(text="hello")
                except Exception as error:
                    return Answer(f"{type(error).__name__}: {error}")
                return Answer("the tool did not raise")

            result = _run_adapter(self.build(behaviour), "fail", [_note_tool(fail)], 60_000)
            self.assertIs(result.status, ExitStatus.COMPLETED)
            self.assertEqual(result.final_message, "LookupError: the ledger is closed")
            self.assertIsNone(result.usage)
            self.assertIsNone(result.error)
            self.assertEqual(calls.entries(), [{"text": "hello"}])

    def test_reported_usage_is_preserved_without_an_invented_cost(self) -> None:
        result = _run_adapter(self.build(lambda message, tools: Answer("done", USAGE)), "go", [], 60_000)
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

        without_tools = _run_adapter(self.build(behaviour), "go", [], 60_000)
        self.assertIsNone(without_tools.usage)
        with_tool = _run_adapter(self.build(behaviour), "go", [_note_tool(record_note)], 60_000)
        self.assertIs(with_tool.status, ExitStatus.COMPLETED)
        self.assertEqual(with_tool.final_message, "done")
        self.assertIsNone(with_tool.usage)

    def test_a_fault_of_the_agent_is_a_result_not_an_exception(self) -> None:
        def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
            raise RuntimeError("scripted failure")

        result = _run_adapter(self.build(behaviour), "go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        self.assertIsNone(result.usage)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertTrue(result.error.code)
        self.assertIn("scripted failure", result.error.message)

    def test_an_expired_deadline_times_out_without_running_a_tool(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(**arguments)
                return {"ran": arguments["text"]}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                answer = tools[0].call(text="too late")
                return Answer(f"tool ran: {answer['ran']}")

            result = _run_adapter(self.build(behaviour), "go", [_note_tool(record_note)], -1)
            self.assertIs(result.status, ExitStatus.TIMED_OUT)
            self.assertIsNone(result.final_message)
            self.assertIsNone(result.usage)
            self.assertIsNone(result.error)
            self.assertEqual(calls.entries(), [])

    def test_a_short_deadline_times_out_without_running_a_tool(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            calls = _CallLog(Path(directory))

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(**arguments)
                return {"ran": arguments["text"]}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                time.sleep(DELAYED_CALL_SECONDS)
                answer = tools[0].call(text="too late")
                return Answer(f"tool ran: {answer['ran']}")

            result = _run_adapter(
                self.build(behaviour), "go", [_note_tool(record_note)], SHORT_DEADLINE_MS
            )
            self.assertIs(result.status, ExitStatus.TIMED_OUT)
            self.assertIsNone(result.final_message)
            self.assertIsNone(result.usage)
            self.assertIsNone(result.error)
            self.assertEqual(calls.entries(), [])

    def test_stop_ends_a_running_agent_before_its_next_tool_call(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            calls = _CallLog(root)
            started = root / "started"
            release = root / "release"

            def record_note(**arguments: Any) -> dict[str, Any]:
                calls.add(**arguments)
                if arguments["text"] == "first":
                    _mark(started)
                    _wait_for_mark(release)
                return {"text": arguments["text"]}

            def behaviour(message: str, tools: Sequence[AgentTool]) -> Answer:
                first = tools[0].call(text="first")
                second = tools[0].call(text="second")
                return Answer(f"{first['text']}+{second['text']}")

            adapter = self.build(behaviour)

            def episode() -> dict[str, Any]:
                finished: list[AgentResult | BaseException] = []
                done = threading.Event()

                def work() -> None:
                    try:
                        finished.append(adapter.run("go", [_note_tool(record_note)], 60_000))
                    except BaseException as error:
                        finished.append(error)
                    finally:
                        done.set()

                worker = threading.Thread(target=work, daemon=True)
                worker.start()
                started_in_time = False
                try:
                    deadline = time.monotonic() + LIFECYCLE_TIMEOUT_SECONDS
                    while time.monotonic() < deadline:
                        if started.exists():
                            started_in_time = True
                            break
                        if done.is_set():
                            started_in_time = started.exists()
                            break
                        time.sleep(0.01)
                    else:
                        started_in_time = started.exists()
                    if started_in_time:
                        adapter.stop()
                finally:
                    _mark(release)
                    ended = done.wait(LIFECYCLE_TIMEOUT_SECONDS)
                worker.join(LIFECYCLE_TIMEOUT_SECONDS)
                worker_alive = worker.is_alive()
                outcome: dict[str, Any] = {
                    "started_in_time": started_in_time,
                    "ended": ended,
                    "worker_alive": worker_alive,
                    "result": None,
                    "error": None,
                    "again": None,
                }
                if len(finished) != 1 or not isinstance(finished[0], AgentResult):
                    outcome["error"] = f"run did not return one result: {finished!r}"
                    return outcome
                result = finished[0]
                outcome["result"] = result
                if ended and not worker_alive and result.status is ExitStatus.STOPPED:

                    def plain_note(**arguments: Any) -> dict[str, Any]:
                        return {"text": arguments["text"]}

                    outcome["again"] = adapter.run("go", [_note_tool(plain_note)], 60_000)
                return outcome

            outcome = _bounded_probe(episode)
            self.assertTrue(outcome["started_in_time"], "the first tool call did not start")
            self.assertTrue(outcome["ended"], "the run worker did not end after stop")
            self.assertFalse(outcome["worker_alive"])
            if outcome["error"] is not None:
                self.fail(outcome["error"])
            result = outcome["result"]
            self.assertIsInstance(result, AgentResult)
            assert isinstance(result, AgentResult)
            self.assertIs(result.status, ExitStatus.STOPPED)
            self.assertIsNone(result.final_message)
            self.assertIsNone(result.usage)
            self.assertEqual(calls.entries(), [{"text": "first"}])

            again = outcome["again"]
            self.assertIsInstance(again, AgentResult)
            assert isinstance(again, AgentResult)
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
        self._stopping: tuple[Any, Any, Any] | None = None

    def version(self) -> AgentVersion:
        return VERSION

    def stop(self) -> None:
        if self._stopping is not None:
            stop, stopped, process = self._stopping
            stop.set()
            if not stopped.wait(LIFECYCLE_TIMEOUT_SECONDS) and process.is_alive():
                process.kill()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        context = multiprocessing.get_context("fork")
        stop, stopped = context.Event(), context.Event()
        receive, send = context.Pipe(duplex=False)

        def child() -> None:
            receive.close()
            inner = InProcessAgent(VERSION, self._behaviour)

            def check_stop() -> None:
                if stop.wait(LIFECYCLE_TIMEOUT_SECONDS):
                    inner.stop()
                    stopped.set()

            threading.Thread(target=check_stop, daemon=True).start()
            result = inner.run(message, tools, deadline_ms)
            send.send(result)
            send.close()

        process = context.Process(target=child)
        self._stopping = (stop, stopped, process)
        process.start()
        send.close()
        try:
            if not receive.poll(LIFECYCLE_TIMEOUT_SECONDS):
                raise TimeoutError("the isolated agent did not return a result")
            result: AgentResult = receive.recv()
        finally:
            receive.close()
            process.join(LIFECYCLE_TIMEOUT_SECONDS)
            if process.is_alive():
                process.kill()
                process.join(LIFECYCLE_TIMEOUT_SECONDS)
            self._stopping = None
        return result


class _TerminatingProcessAdapter:
    """Ends its child immediately on stop; a missing result becomes a stopped result."""

    def __init__(self, behaviour: Behaviour) -> None:
        self._behaviour = behaviour
        self._process: Any = None

    def version(self) -> AgentVersion:
        return VERSION

    def stop(self) -> None:
        process = self._process
        if process is not None and process.is_alive():
            process.kill()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        context = multiprocessing.get_context("fork")
        receive, send = context.Pipe(duplex=False)

        def child() -> None:
            receive.close()
            result = InProcessAgent(VERSION, self._behaviour).run(message, tools, deadline_ms)
            send.send(result)
            send.close()

        process = context.Process(target=child)
        self._process = process
        process.start()
        send.close()
        try:
            if not receive.poll(LIFECYCLE_TIMEOUT_SECONDS):
                raise TimeoutError("the terminating agent did not return a result")
            try:
                return receive.recv()
            except EOFError:
                return AgentResult(ExitStatus.STOPPED, VERSION, None, None)
        finally:
            receive.close()
            process.join(LIFECYCLE_TIMEOUT_SECONDS)
            if process.is_alive():
                process.kill()
                process.join(LIFECYCLE_TIMEOUT_SECONDS)
            self._process = None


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
        self._cache: dict[Any, Any] = {}

    def version(self) -> AgentVersion:
        return self._inner.version()

    def stop(self) -> None:
        if self._fault == "blocks_stop":
            threading.Event().wait()
        elif self._fault != "ignores_stop":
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
        if self._fault == "caches_identical_calls":

            def cached_by_arguments(tool: AgentTool) -> AgentTool:
                def call(**arguments: Any) -> Any:
                    key = (tool.name, json.dumps(arguments, sort_keys=True, default=repr))
                    if key not in self._cache:
                        self._cache[key] = tool.call(**arguments)
                    return self._cache[key]

                return replace(tool, call=call)

            return self._inner.run(message, [cached_by_arguments(tool) for tool in tools], deadline_ms)
        if self._fault == "forwards_first_tool_only":
            return self._inner.run(message, tools[:1], deadline_ms)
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
        if self._fault == "invents_timeout_cost":
            result = self._inner.run(message, tools, deadline_ms)
            if result.status is ExitStatus.TIMED_OUT:
                return replace(result, usage=(ModelUsage("usage-timeout", "invented", cost_microusd=1),))
            return result
        if self._fault == "multiplies_deadline":
            return self._inner.run(message, tools, deadline_ms * 1000)
        if self._fault in ("ignores_stop", "blocks_stop"):
            return self._inner.run(message, tools, deadline_ms)
        if self._fault == "runs_tool_after_deadline":
            if deadline_ms < 0:
                result = self._inner.run(message, tools, 60_000)
                return replace(result, status=ExitStatus.TIMED_OUT, final_message=None)
            return self._inner.run(message, tools, deadline_ms)
        if self._fault == "retries_tool_error":

            def retried(tool: AgentTool) -> AgentTool:
                def call(**arguments: Any) -> Any:
                    try:
                        return tool.call(**arguments)
                    except LookupError:
                        return tool.call(**arguments)

                return replace(tool, call=call)

            return self._inner.run(message, [retried(tool) for tool in tools], deadline_ms)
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

    def test_the_stop_test_tolerates_a_terminated_child_process(self) -> None:
        class Probe(AgentAdapterConformance, unittest.TestCase):
            def build(self, behaviour: Behaviour) -> AgentAdapter:
                return _TerminatingProcessAdapter(behaviour)

        result = unittest.TestResult()
        Probe("test_stop_ends_a_running_agent_before_its_next_tool_call").run(result)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])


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

    def test_a_cached_identical_tool_call_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "caches_identical_calls",
            "test_an_identical_repeated_tool_call_reaches_the_tool_each_time",
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_a_forwarded_subset_of_tools_fails_the_conformance_suite(self) -> None:
        result = _run_conformance("forwards_first_tool_only", "test_every_tool_reaches_the_agent")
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

    def test_an_invented_timeout_cost_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "invents_timeout_cost",
            "test_an_expired_deadline_times_out_without_running_a_tool",
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_a_scaled_deadline_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "multiplies_deadline",
            "test_a_short_deadline_times_out_without_running_a_tool",
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_an_ignored_stop_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "ignores_stop", "test_stop_ends_a_running_agent_before_its_next_tool_call"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_a_stop_that_never_returns_fails_without_leaving_a_worker(self) -> None:
        result = _run_conformance(
            "blocks_stop", "test_stop_ends_a_running_agent_before_its_next_tool_call"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(multiprocessing.active_children(), [])

    def test_a_dropped_tool_call_fails_the_stop_conformance_test(self) -> None:
        result = _run_conformance(
            "drops_tool_call", "test_stop_ends_a_running_agent_before_its_next_tool_call"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_a_tool_run_after_the_deadline_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "runs_tool_after_deadline",
            "test_an_expired_deadline_times_out_without_running_a_tool",
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)

    def test_a_retried_tool_error_fails_the_conformance_suite(self) -> None:
        result = _run_conformance(
            "retries_tool_error", "test_a_tool_error_reaches_the_agent_unchanged"
        )
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)


if __name__ == "__main__":
    unittest.main()
