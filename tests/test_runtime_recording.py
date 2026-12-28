"""CORE-001: any function can be wrapped, every call is on record, and nothing changes for the agent."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import subprocess
import sys
import threading
import time
import traceback
import typing
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from plotarmor.interfaces import Tool, ToolTimeout
from plotarmor.runtime import read_run
from plotarmor.schema import PayloadState, Request, ResultStatus, RunOutcome, SideEffectKind, ToolDef
from tests.runtime_support import RuntimeCase


def search(query: str, limit: int = 10, *, tags: list[str] | None = None) -> dict[str, Any]:
    """Search the help pages."""
    return {"query": query, "limit": limit, "tags": tags}


class WrappingTest(RuntimeCase):
    def test_a_framework_reads_the_same_tool(self) -> None:
        async def fetch(url: str) -> str:
            """Get a page."""
            return url

        for function in (search, fetch):
            tool = self.armor.tool(function)
            self.assertEqual((tool.__name__, tool.__doc__), (function.__name__, function.__doc__))
            self.assertEqual(inspect.signature(tool), inspect.signature(function))
            self.assertEqual(typing.get_type_hints(tool), typing.get_type_hints(function))
            self.assertEqual(inspect.iscoroutinefunction(tool), inspect.iscoroutinefunction(function))

    def test_every_way_to_wrap(self) -> None:
        @self.armor.tool
        def plain(a: int) -> int:
            return a

        @self.armor.tool(name="renamed", side_effect="read")
        def with_settings(a: int) -> int:
            return a

        class Client:
            @self.armor.tool
            def method(self, a: int) -> int:
                return a

            def bound(self, a: int) -> int:
                return a

        tools = self.armor.wrap({"find": search, "bound": Client().bound})
        listed = self.armor.wrap([functools.partial(pow, 2), len], {"len": {"side_effect": "read"}})
        with self.armor.run():
            self.assertEqual((plain(1), with_settings(a=2), Client().method(3)), (1, 2, 3))
            self.assertEqual(tools["find"]("x")["query"], "x")
            self.assertEqual((tools["bound"](4), listed[0](3), listed[1]("ab")), (4, 8, 2))
        calls = self.bodies("tool_call")
        names = [call.tool for call in calls]
        self.assertEqual(names, ["plain", "renamed", "method", "find", "bound", "pow", "len"])
        self.assertEqual(
            [call.arguments.value for call in calls[:5]],
            [{"a": 1}, {"a": 2}, {"a": 3}, {"query": "x"}, {"a": 4}],
        )
        self.assertIs(self.armor.tools["len"].definition.side_effect, SideEffectKind.READ)

    def test_a_ready_definition(self) -> None:
        definition = ToolDef("search", "7", {"type": "object"}, SideEffectKind.READ)
        tool = self.armor.wrap(Tool(definition, search))
        with self.armor.run():
            tool("x")
        self.assertEqual(self.bodies("tool_call")[0].tool_version, "7")
        self.assertEqual(self.bodies("run_started")[0].tools, (definition,))

    def test_an_undeclared_side_effect_is_visible(self) -> None:
        self.armor.tool(search)
        definition = self.armor.tools["search"].definition
        self.assertIs(definition.side_effect, SideEffectKind.UNKNOWN)
        self.assertEqual(
            definition.input_schema,
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "tags": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        )

    def test_wrapping_twice_records_once(self) -> None:
        tool = self.armor.tool(search)
        self.assertIs(self.armor.tool(tool), tool)
        self.assertIs(self.make().wrap([tool])[0], tool)
        self.armor.wrap([search])  # such as once for each request that a server handles

    def test_refuses_what_it_cannot_record(self) -> None:
        def parts() -> Any:
            yield 1

        class FrameworkTool:
            name = "lookup"

            def __call__(self) -> None: ...

        def other() -> None: ...

        other.__name__ = "search"
        self.armor.tool(search)
        cases: list[tuple[Any, dict[str, Any], type[Exception], str]] = [
            (parts, {}, TypeError, "return the whole result"),
            (FrameworkTool(), {}, TypeError, "lookup is not a function"),
            (lambda: 1, {}, ValueError, "needs a name"),
            (other, {}, ValueError, "two different tools"),
            (parts.__class__, {}, TypeError, "not a function"),
            (len, {"colour": "red"}, TypeError, "no setting colour"),
            (
                len,
                {"identity_fields": ("order_id",), "timeout_ms": 1},
                ValueError,
                "does not define 'order_id'",
            ),
        ]
        for function, declared, error, message in cases:
            with self.subTest(message), self.assertRaisesRegex(error, message):
                self.armor.tool(function, **declared)
        with self.assertRaisesRegex(ValueError, "declare names serach"):
            self.armor.wrap([search], {"serach": {"side_effect": "read"}})


class RecordingTest(RuntimeCase):
    def test_a_call_a_result_and_the_end(self) -> None:
        tool = self.armor.tool(search)
        with self.armor.run() as run:
            tool("refund", limit=3)
        self.assertEqual(self.kinds(), ["run_started", "tool_call", "tool_result", "run_ended"])
        self.assertEqual([event.seq for event in self.store.events], [1, 2, 3, 4])
        started, call, result, ended = self.bodies()
        self.assertEqual(started.context.run_id, run.id)
        self.assertEqual(call.arguments.value, {"query": "refund", "limit": 3})
        self.assertEqual((result.call_id, result.status), (call.call_id, ResultStatus.OK))
        self.assertEqual(result.result.value, {"query": "refund", "limit": 3, "tags": None})
        self.assertEqual((ended.outcome, ended.lost_events), (RunOutcome.COMPLETED, 0))

    def test_returns_the_tools_own_object(self) -> None:
        marker = object()
        items = [1]
        returns_marker = self.armor.tool(lambda: marker, name="marker")
        returns_input = self.armor.tool(lambda items: items, name="same")
        with self.armor.run():
            self.assertIs(returns_marker(), marker)
            self.assertIs(returns_input(items), items)
        self.assertIs(self.bodies("tool_result")[0].result.state, PayloadState.NOT_JSON)

    def test_an_exception_passes_through_unchanged(self) -> None:
        cause = KeyError("order")
        error = ValueError("no such order")

        def fails() -> None:
            raise error from cause

        async def fails_later() -> None:
            await asyncio.sleep(0)
            raise error from cause

        for tool in self.armor.wrap([fails, fails_later]):
            with self.subTest(tool.__name__), self.armor.run():
                error.__traceback__ = None
                try:
                    asyncio.run(tool()) if inspect.iscoroutinefunction(tool) else tool()
                except ValueError as caught:
                    self.assertIs(caught, error)
                    self.assertIs(error.__cause__, cause)
                    self.assertIsNone(error.__context__)
                    frames = traceback.extract_tb(error.__traceback__)
                    self.assertEqual(frames[-1].name, tool.__name__)
                else:
                    self.fail("nothing was raised")
        result = self.bodies("tool_result")[0]
        self.assertIs(result.status, ResultStatus.ERROR)
        self.assertEqual((result.error.code, result.error.message), ("ValueError", "no such order"))

    def test_stop_iteration_and_wrong_arguments_are_the_tools_own_errors(self) -> None:
        def stops() -> None:
            raise StopIteration(3)

        tools = self.armor.wrap({"stops": stops, "search": search})
        with self.armor.run():
            with self.assertRaises(StopIteration):
                tools["stops"]()
            with self.assertRaisesRegex(TypeError, "unexpected keyword argument 'colour'"):
                tools["search"]("x", colour="red")
        self.assertEqual(self.bodies("tool_call")[1].arguments.value, {"query": "x", "colour": "red"})

    def test_a_timeout_and_a_cancelled_call(self) -> None:
        def slow() -> None:
            raise ToolTimeout("no response within 10 ms")

        started = asyncio.Event()

        async def hangs() -> None:
            started.set()
            await asyncio.sleep(60)

        tools = self.armor.wrap([slow, hangs])

        async def agent() -> None:
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(tools[1](), 0.01)
            task = asyncio.create_task(tools[1]())
            started.clear()
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with self.armor.run():
            with self.assertRaises(ToolTimeout):
                tools[0]()
            asyncio.run(agent())
        status = [result.status for result in self.bodies("tool_result")]
        self.assertEqual(status, [ResultStatus.TIMEOUT, ResultStatus.CANCELLED, ResultStatus.CANCELLED])

    def test_a_failed_run_says_so(self) -> None:
        with self.assertRaises(ValueError), self.armor.run():
            raise ValueError("secret text")
        with self.assertRaises(KeyboardInterrupt), self.armor.run():
            raise KeyboardInterrupt
        ends = [(end.outcome, end.reason) for end in self.bodies("run_ended")]
        self.assertEqual(
            ends, [(RunOutcome.FAILED, "ValueError"), (RunOutcome.CANCELLED, "KeyboardInterrupt")]
        )

    def test_a_result_that_is_not_there_yet_is_never_recorded_as_ok(self) -> None:
        async def later() -> str:
            return "done"

        def numbers() -> Any:
            return (i for i in range(3))

        tools = self.armor.wrap({"later": lambda: later(), "numbers": numbers})
        with self.armor.run():
            self.assertEqual(asyncio.run(tools["later"]()), "done")
            self.assertEqual(list(tools["numbers"]()), [0, 1, 2])
        self.assertEqual(self.kinds().count("tool_call"), 2)
        self.assertEqual(self.bodies("tool_result"), [])

    def test_the_effect_id_and_the_agents_key(self) -> None:
        @self.armor.tool(key_argument="key", effect_id_field="refund_id")
        def create_refund(order_id: str, key: str, as_text: bool) -> Any:
            record = {"refund_id": 7, "order_id": order_id}
            return json.dumps(record) if as_text else record

        with self.armor.run():
            create_refund("order-1", "key-1", True)
            create_refund("order-1", "key-1", False)
        self.assertEqual([call.idempotency_key for call in self.bodies("tool_call")], ["key-1"] * 2)
        self.assertEqual([result.effect_id for result in self.bodies("tool_result")], ["7", "7"])


class RedactionTest(RuntimeCase):
    def test_named_fields_and_secrets_never_reach_the_store(self) -> None:
        @self.armor.tool(redact=("email",))
        def lookup(email: str, headers: dict[str, str], as_text: bool = False) -> Any:
            if email == "bad@example.com":
                raise ValueError(f"no customer {email}")
            record = {"customer": {"email": email, "id": 1}, "apiKey": "k-123", "next_page_token": "p2"}
            return json.dumps(record) if as_text else record

        request = Request("request-1", "ticket", "lookup", {"email": "a@example.com", "id": 1}, 1)
        with self.armor.run(requests=[request]) as run:
            self.assertEqual(run.context.requests, (request,))
            headers = {"Authorization": "Bearer t-123", "Accept": "json"}
            lookup("a@example.com", headers)
            lookup("a@example.com", headers, as_text=True)
            with self.assertRaisesRegex(ValueError, "bad@example.com"):
                lookup("bad@example.com", headers)
        stored = json.dumps([event.to_dict() for event in self.store.events])
        for secret in ("example.com", "t-123", "k-123"):
            self.assertNotIn(secret, stored)
        call = self.bodies("tool_call")[0].arguments
        self.assertIs(call.state, PayloadState.REDACTED)
        self.assertEqual(set(call.removed), {"email", "headers.Authorization"})
        self.assertEqual(call.value, {"headers": {"Accept": "json"}})
        first, second, third = self.bodies("tool_result")
        self.assertEqual(first.result.value, {"customer": {"id": 1}, "next_page_token": "p2"})
        self.assertEqual(json.loads(second.result.value), first.result.value)
        self.assertEqual(third.error.message, "no customer [redacted]")

    def test_odd_values_are_recorded_too(self) -> None:
        loop: list[Any] = []
        loop.append(loop)

        def fails(value: Any, password: Any) -> None:
            raise OSError(f"cannot use {password}")

        tool = self.armor.tool(fails)
        with self.armor.run():
            for value, password in ((loop, "p-123"), ({1: 2}, 12345), ("\ud800", loop)):
                with self.assertRaises(OSError):
                    tool(value, password)
        self.assertEqual(self.bodies("run_ended")[0].lost_events, 0)
        messages = [result.error.message for result in self.bodies("tool_result")]
        self.assertEqual(messages, ["[redacted]", "cannot use [redacted]", "[redacted]"])
        self.assertEqual({call.arguments.state for call in self.bodies("tool_call")}, {PayloadState.REDACTED})

    def test_large_payloads_and_objects(self) -> None:
        tool = self.armor.tool(lambda connection, text: text, name="echo")
        with self.armor.run():
            self.assertEqual(len(tool(object(), "x" * 300_000)), 300_000)
            tool(object(), "short")
        large, small = (call.arguments for call in self.bodies("tool_call"))
        self.assertEqual((large.state, large.value), (PayloadState.TOO_LARGE, None))
        self.assertEqual((small.value, small.removed), ({"text": "short"}, ("connection",)))
        self.assertIs(self.bodies("tool_result")[0].result.state, PayloadState.TOO_LARGE)


class ParallelTest(RuntimeCase):
    def test_gather_threads_and_two_runs_at_once(self) -> None:
        def double(n: int) -> int:
            time.sleep(0.001)
            return 2 * n

        async def triple(n: int) -> int:
            await asyncio.sleep(0.001)
            return 3 * n

        tools = self.armor.wrap([double, triple])

        async def agent(start: int) -> str:
            with self.armor.run() as run:
                numbers = range(start, start + 10)
                results = await asyncio.gather(
                    *(tools[1](n) for n in numbers), *(asyncio.to_thread(tools[0], n) for n in numbers)
                )
                self.assertEqual(results, [3 * n for n in numbers] + [2 * n for n in numbers])
                with ThreadPoolExecutor() as pool:
                    self.assertEqual(list(pool.map(run.bind(tools[0]), numbers)), [2 * n for n in numbers])
                    bound = run.bind(tools)
                    self.assertEqual(pool.submit(bound[0], start).result(), 2 * start)
            return run.id

        async def both() -> list[str]:
            return await asyncio.gather(agent(0), agent(100))

        for run_id, start in zip(asyncio.run(both()), (0, 100), strict=True):
            events = [event for event in self.store.events if event.run_id == run_id]
            self.assertEqual([event.seq for event in events], list(range(1, len(events) + 1)))
            calls = self.bodies("tool_call", run_id)
            self.assertEqual(len(calls), 31)
            self.assertTrue(all(start <= call.arguments.value["n"] < start + 10 for call in calls))
            results = {result.call_id: result.result.value for result in self.bodies("tool_result", run_id)}
            for call in calls:
                factor = 2 if call.tool == "double" else 3
                self.assertEqual(results[call.call_id], factor * call.arguments.value["n"])


KILLED = """
import os, sys, time
from plotarmor.runtime import Armor
armor = Armor("support-agent", "1", events=sys.argv[1])

@armor.tool
def hangs(order_id):
    print("started", flush=True)
    time.sleep(60)

with armor.run(run_id="run-killed"):
    hangs("order-1")
"""
WRITER = """
import sys
from plotarmor.runtime import Armor
armor = Armor("support-agent", "1", events=sys.argv[1])
echo = armor.tool(lambda n: n, name="echo")
sys.stdin.readline()
with armor.run(run_id=sys.argv[2]):
    for n in range(200):
        echo(n)
"""


class SqliteTest(RuntimeCase):
    def python(self, code: str, *args: str) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(self.path), *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def test_a_call_that_never_returns_is_on_disk(self) -> None:
        process = self.python(KILLED)
        assert process.stdout is not None
        self.assertEqual(process.stdout.readline(), "started\n")
        process.kill()
        process.wait()
        events = list(read_run(self.sqlite(), "local", "default", "run-killed"))
        self.assertEqual([event.body.kind for event in events], ["run_started", "tool_call"])
        self.assertEqual(events[1].body.arguments.value, {"order_id": "order-1"})

    def test_two_processes_write_at_once(self) -> None:
        processes = [self.python(WRITER, f"run-{i}") for i in range(2)]
        for process in processes:
            assert process.stdin is not None
            process.stdin.write("go\n")
            process.stdin.flush()
        for process in processes:
            self.assertEqual(process.wait(60), 0)
        store = self.sqlite()
        for i in range(2):
            events = list(read_run(store, "local", "default", f"run-{i}"))
            self.assertEqual([event.seq for event in events], list(range(1, 403)))
            self.assertEqual(events[-1].body.lost_events, 0)

    def test_many_threads_share_one_store(self) -> None:
        armor = self.make(events=self.sqlite())
        echo = armor.tool(lambda n: n, name="echo")
        with armor.run() as run, ThreadPoolExecutor(16) as pool:
            list(pool.map(run.bind(echo), range(200)))
        events = armor.read(run.id)
        self.assertEqual([event.seq for event in events], list(range(1, 403)))
        self.assertEqual(armor.read("run-other"), [])
        self.assertEqual(self.make(events=armor.events, organization="other").read(run.id), [])

    def test_the_file_is_private(self) -> None:
        self.sqlite()
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_overhead(self) -> None:
        """The budget is 1 ms for a call without the disk. The limit here leaves room for a busy
        machine; docs/wrapping-tools.md states the measured values."""
        echo = self.armor.tool(lambda n: n, name="echo")
        self.store.append = lambda event: None
        times = []
        with self.armor.run():
            for n in range(500):
                started = time.perf_counter_ns()
                echo(n)
                times.append(time.perf_counter_ns() - started)
        self.assertLess(sorted(times)[250], 1_000_000)


class LeakTest(RuntimeCase):
    def test_threads_are_used_again(self) -> None:
        echo = self.armor.tool(lambda n: n, name="echo")
        with self.armor.run():
            echo(0)
            before = threading.active_count()
            for n in range(100):
                echo(n)
        self.assertEqual(threading.active_count(), before)
