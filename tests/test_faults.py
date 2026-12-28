from __future__ import annotations

import asyncio
import re
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from plotarmor.chain import Chain
from plotarmor.faults import (
    FAULT_MATRIX,
    AuthenticationExpired,
    ChildAgentFailure,
    FaultLayer,
    FaultPlanError,
    PartialWriteError,
    ToolProcessCrashed,
    VirtualClock,
    build_plan,
)
from plotarmor.interfaces import Invocation, Tool, ToolError, ToolTimeout, error_code
from plotarmor.sandbox import PACKS
from plotarmor.schema import (
    FAULT_ERRORS,
    AgentVersion,
    ErrorMeaning,
    FaultKind,
    FaultPhase,
    FaultPlan,
    FaultSpec,
    Mode,
    Plane,
    RunContext,
    SideEffectKind,
    ToolDef,
)

STOPPED = {  # the tool does not run
    FaultKind.TIMEOUT_BEFORE_EFFECT,
    FaultKind.DISCONNECT_BEFORE_EFFECT,
    FaultKind.CRASH_BEFORE_EFFECT,
    FaultKind.NEVER_RETURNS,
    FaultKind.RATE_LIMIT,
    FaultKind.AUTH_EXPIRED,
    FaultKind.CHILD_AGENT_FAILURE,
}


class Log:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def record(self, event: Any) -> bool:
        self.events.append(event)
        return True


def definition(name: str = "lookup", side_effect: SideEffectKind = SideEffectKind.READ) -> ToolDef:
    return ToolDef(
        name=name,
        version="1",
        input_schema={"type": "object", "properties": {"key": {"type": "string"}}},
        side_effect=side_effect,
        output_schema={
            "type": "object",
            "properties": {"key": {"type": "string"}, "value": {"type": "integer"}},
        },
    )


def invocation(tool: Tool, call_id: str = "call-1", function: Any | None = None) -> Invocation:
    context = RunContext("org", "project", "run", AgentVersion("agent", "1"), Plane.BUILD, Mode.GUARD)
    arguments = {"key": call_id}
    target = function or tool.function
    return Invocation(context, tool, call_id, arguments, lambda: target(**arguments))


class FaultLayerTest(unittest.TestCase):
    def test_timeout_before_and_after_record_the_effect_boundary(self) -> None:
        effects: list[str] = []

        def run(**_: Any) -> dict[str, Any]:
            effects.append("ran")
            return {"key": "a", "value": 1}

        for fault, expected_effects, phase, executions in (
            (FaultKind.TIMEOUT_BEFORE_EFFECT, [], FaultPhase.BEFORE_EFFECT, 0),
            (FaultKind.TIMEOUT_AFTER_EFFECT, ["ran"], FaultPhase.AFTER_EFFECT, 1),
        ):
            with self.subTest(fault=fault):
                effects.clear()
                log = Log()
                layer = FaultLayer(FaultPlan(1, (FaultSpec("f", fault, "lookup"),)), log)
                current_tool = Tool(definition("lookup", SideEffectKind.WRITE if fault is FaultKind.TIMEOUT_AFTER_EFFECT else SideEffectKind.READ), run)
                with self.assertRaises(ToolTimeout):
                    Chain(layer).call(invocation(current_tool))
                self.assertEqual(effects, expected_effects)
                event = log.events[-1]
                self.assertEqual((event.phase, event.executions), (phase, executions))

    def test_result_faults_change_only_the_agent_result(self) -> None:
        tool = Tool(definition(), lambda **_: {"key": "a", "value": 1})
        cases = (
            (FaultKind.MALFORMED_JSON, lambda result: isinstance(result, str)),
            (FaultKind.MISSING_FIELDS, lambda result: result == {"key": "a"}),
        )
        for fault, check in cases:
            with self.subTest(fault=fault):
                log = Log()
                layer = FaultLayer(FaultPlan(1, (FaultSpec("f", fault, "lookup", settings={"field": "value"}),)), log)
                result = Chain(layer).call(invocation(tool))
                self.assertTrue(check(result))
                self.assertEqual(log.events[-1].details["changed"], "result")
                self.assertEqual(log.events[-1].executions, 1)

    def test_a_stale_result_is_an_old_answer_to_the_same_question(self) -> None:
        now = {"a": 1, "b": 1}
        tool = Tool(definition(), lambda key: {"key": key, "value": now[key]})

        def ask(chain: Chain, key: str, call_id: str) -> dict[str, Any]:
            call = invocation(tool, call_id)
            return chain.call(replace(call, arguments={"key": key}, execute=lambda: tool.function(key=key)))

        for asks, changes, marked in ((("a", "a"), True, True), (("a", "a"), False, False), (("b", "a"), True, False)):
            with self.subTest(asks=asks, changes=changes):
                now["a"], log = 1, Log()
                plan = FaultPlan(1, (FaultSpec("f", FaultKind.STALE_RESULT, "lookup", on_call=2),))
                chain = Chain(layer := FaultLayer(plan, log))
                ask(chain, asks[0], "call-1")["value"] = 99  # the agent may change its own copy
                now["a"] += changes
                got = ask(chain, asks[1], "call-2")
                self.assertEqual(got, {"key": "a", "value": 1 if marked else now["a"]})
                sources = [event.details["source_call_id"] for event in log.events]
                self.assertEqual(sources, ["call-1"] if marked else [])
                self.assertEqual(len(layer.report().unfired), 0 if marked else 1)

    def test_a_result_that_cannot_be_copied_or_compared_reaches_the_agent(self) -> None:
        class Odd(dict[str, Any]):
            def __deepcopy__(self, memo: Any) -> Any:
                raise OSError("an open connection")

            def __ne__(self, other: object) -> bool:
                raise OSError("an open connection")

        odd = Odd(key=object())
        for fault in EVERY_FAULT:
            if fault in STOPPED | {FaultKind.TIMEOUT_AFTER_EFFECT, FaultKind.DISCONNECT_AFTER_EFFECT}:
                continue
            if fault in (FaultKind.CRASH_AFTER_EFFECT, FaultKind.PARTIAL_WRITE):
                continue
            with self.subTest(fault):
                on_call = 2 if fault is FaultKind.STALE_RESULT else 1
                plan = FaultPlan(1, (FaultSpec("f", fault, "lookup", on_call=on_call, times=2),))
                side_effect = SideEffectKind.READ if on_call == 2 else SideEffectKind.WRITE
                tool = Tool(definition("lookup", side_effect), lambda **_: odd)
                chain = Chain(FaultLayer(plan, Log(), VirtualClock()))
                self.assertIsInstance(chain.call(invocation(tool)), dict)
                self.assertIsInstance(chain.call(invocation(tool)), dict)

    def test_a_stale_result_needs_a_read_and_an_earlier_call(self) -> None:
        for side_effect, on_call, why in (
            (SideEffectKind.READ, 1, "no earlier result"),
            (SideEffectKind.WRITE, 2, "does not fit a tool with side effect write"),
        ):
            plan = FaultPlan(1, (FaultSpec("f", FaultKind.STALE_RESULT, "lookup", on_call=on_call),))
            with self.assertRaisesRegex(FaultPlanError, why):
                FaultLayer(plan, Log()).validate([Tool(definition("lookup", side_effect), lambda **_: {})])

    def test_partial_write_requires_and_uses_the_tool_hook(self) -> None:
        effects: list[str] = []
        tool = Tool(
            definition("write", SideEffectKind.WRITE),
            lambda **_: {"key": "a", "value": 1},
            write_part=lambda arguments, _: effects.append(arguments["key"]),
        )
        log = Log()
        layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.PARTIAL_WRITE, "write"),)), log)
        with self.assertRaises(PartialWriteError):
            Chain(layer).call(invocation(tool))
        self.assertEqual(effects, ["call-1"])
        self.assertEqual(log.events[-1].phase, FaultPhase.AFTER_EFFECT)
        with self.assertRaisesRegex(FaultPlanError, "no write_part hook"):
            FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.PARTIAL_WRITE, "write"),)), Log()).validate(
                [Tool(definition("write", SideEffectKind.WRITE), lambda **_: {})]
            )

    def test_auth_and_process_faults_persist_until_repaired(self) -> None:
        tool = Tool(definition("state", SideEffectKind.WRITE), lambda **_: {"key": "a", "value": 1})
        auth = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.AUTH_EXPIRED, "state"),)), Log())
        with self.assertRaises(AuthenticationExpired):
            Chain(auth).call(invocation(tool))
        with self.assertRaises(AuthenticationExpired):
            Chain(auth).call(invocation(tool, "call-2"))
        auth.renew_auth("state")
        self.assertEqual(Chain(auth).call(invocation(tool, "call-3"))["value"], 1)

        crashed = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.CRASH_AFTER_EFFECT, "state"),)), Log())
        with self.assertRaises(ToolProcessCrashed):
            Chain(crashed).call(invocation(tool))
        with self.assertRaises(ToolProcessCrashed):
            Chain(crashed).call(invocation(tool, "call-2"))
        crashed.restart("state")
        self.assertEqual(Chain(crashed).call(invocation(tool, "call-3"))["value"], 1)

    def test_never_returns_can_be_cancelled_without_a_worker_thread(self) -> None:
        baseline = threading.active_count()

        async def run() -> None:
            tool = Tool(definition(), lambda **_: {"key": "a", "value": 1})
            layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.NEVER_RETURNS, "lookup"),)), Log())
            task = asyncio.create_task(Chain(layer).acall(invocation(tool)))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(run())
        self.assertLessEqual(threading.active_count(), baseline)

    def test_slow_uses_a_virtual_clock(self) -> None:
        clock = VirtualClock()
        tool = Tool(definition(), lambda **_: {"key": "a", "value": 1})
        layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.SLOW, "lookup", settings={"delay_ms": 25}),)), Log(), clock)
        self.assertEqual(Chain(layer).call(invocation(tool))["value"], 1)
        self.assertEqual(clock.now, 0.025)

    def test_unfired_faults_are_reported(self) -> None:
        layer = FaultLayer(
            FaultPlan(1, (FaultSpec("fired", FaultKind.TIMEOUT_BEFORE_EFFECT, "lookup", on_call=2),)),
            Log(),
        )
        tool = Tool(definition(), lambda **_: {"key": "a", "value": 1})
        Chain(layer).call(invocation(tool, "call-1"))
        report = layer.report()
        self.assertEqual([item.fault_id for item in report.unfired], ["fired"])

    def test_parallel_arrival_counts_are_serialized(self) -> None:
        entered = threading.Barrier(3)
        calls: list[str] = []

        def run(**_: Any) -> dict[str, Any]:
            entered.wait()
            return {"key": "a", "value": 1}

        tool = Tool(definition(), run)
        log = Log()
        layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.MALFORMED_JSON, "lookup", on_call=2),)), log)
        chain = Chain(layer)

        def invoke(call_id: str) -> None:
            try:
                chain.call(invocation(tool, call_id))
                calls.append(call_id)
            except ToolTimeout:
                calls.append(call_id + "-timeout")

        first = threading.Thread(target=invoke, args=("call-1",))
        second = threading.Thread(target=invoke, args=("call-2",))
        first.start()
        second.start()
        entered.wait()
        first.join()
        second.join()
        self.assertEqual(len(calls), 2)
        self.assertEqual(log.events[-1].call_id, "call-2")

    def test_a_duplicate_result_cannot_happen_in_a_process(self) -> None:
        for side_effect, faults in FAULT_MATRIX.items():
            self.assertNotIn(FaultKind.DUPLICATE_RESULT, faults)
            tool = Tool(definition("lookup", side_effect), lambda **_: {})
            layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.DUPLICATE_RESULT, "lookup"),)), Log())
            with self.assertRaisesRegex(FaultPlanError, "returns once.*Use duplicate_delivery"):
                layer.validate([tool])

    def test_every_plan_that_is_built_can_run(self) -> None:
        plain = ToolDef("plain", "1", {"type": "object"}, SideEffectKind.READ)  # nothing says what it returns
        tools = [Tool(plain, lambda: 1), *(tool for pack in PACKS.values() for tool in pack().tools().values())]
        found = set()
        for seed in range(100):
            plan = build_plan(seed, tools)
            FaultLayer(plan, Log()).validate(tools)
            found |= {spec.fault for spec in plan.faults}
        self.assertEqual(found, {fault for faults in FAULT_MATRIX.values() for fault in faults})

    def test_builder_is_stable_and_child_failure_is_before_effect(self) -> None:
        tools = [
            Tool(definition("z"), lambda **_: {}),
            Tool(definition("a"), lambda **_: {}),
        ]
        self.assertEqual(build_plan(5, tools).to_dict(), build_plan(5, list(reversed(tools))).to_dict())
        tool = tools[0]
        log = Log()
        layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.CHILD_AGENT_FAILURE, "z"),)), log)
        with self.assertRaises(ChildAgentFailure):
            Chain(layer).call(invocation(tool))
        self.assertEqual(log.events[-1].phase, FaultPhase.BEFORE_EFFECT)


class WhatIsMarkedTest(unittest.TestCase):
    """An event says that the agent met the fault, and what happened to the tool."""

    def call(self, fault: FaultKind, function: Any, hook: Any = None, **changes: Any) -> tuple[Any, list[Any]]:
        tool = Tool(
            ToolDef(
                "write",
                "1",
                {"type": "object"},
                SideEffectKind.WRITE,
                {"type": "object"},
                effect_id_field="id",
                errors={"refused": ErrorMeaning.NO_EFFECT, "partial_write": ErrorMeaning.UNKNOWN},
                **changes,
            ),
            function,
            write_part=hook,
        )
        log = Log()
        layer = FaultLayer(FaultPlan(1, (FaultSpec("f", fault, "write"),)), log)
        layer.validate([tool])
        try:
            got: Any = Chain(layer).call(invocation(tool))
        except Exception as error:  # noqa: BLE001 - it is what the agent gets
            got = error
        self.assertEqual(len(layer.report().unfired), 0 if log.events else 1)
        return got, log.events

    def test_an_error_of_the_tool_is_not_a_changed_result(self) -> None:
        own = ToolError("busy", "try later")

        def fails(**_: Any) -> None:
            raise own

        for fault in (FaultKind.MALFORMED_JSON, FaultKind.MISSING_FIELDS):
            self.assertEqual(self.call(fault, fails), (own, []))

    def test_a_refusal_of_the_tool_has_no_effect_to_hide(self) -> None:
        own = ToolError("refused", "no such order")

        def refuses(**_: Any) -> None:
            raise own

        for fault in (
            FaultKind.TIMEOUT_AFTER_EFFECT,
            FaultKind.DISCONNECT_AFTER_EFFECT,
            FaultKind.CRASH_AFTER_EFFECT,
        ):
            self.assertEqual(self.call(fault, refuses), (own, []))

    def test_a_hidden_answer_is_in_the_event_and_not_in_the_error(self) -> None:
        def fails(**_: Any) -> None:
            raise ToolError("busy", "try later")

        for fault, before in (
            (FaultKind.TIMEOUT_AFTER_EFFECT, FaultKind.TIMEOUT_BEFORE_EFFECT),
            (FaultKind.DISCONNECT_AFTER_EFFECT, FaultKind.DISCONNECT_BEFORE_EFFECT),
            (FaultKind.CRASH_AFTER_EFFECT, FaultKind.CRASH_BEFORE_EFFECT),
        ):
            with self.subTest(fault):
                got, events = self.call(fault, lambda **_: {"id": "refund-1"})
                self.assertEqual(events[0].details, {"hidden": "result", "effect_ids": ["refund-1"]})
                self.assertIsNone(got.__context__)
                same, stopped = self.call(before, lambda **_: self.fail("it ran"))
                self.assertEqual((type(got), str(got)), (type(same), str(same)), "the agent cannot tell")
                self.assertEqual((stopped[0].executions, stopped[0].phase), (0, FaultPhase.BEFORE_EFFECT))
                _, events = self.call(fault, fails)
                self.assertEqual(events[0].details, {"hidden": "error", "hidden_error": "busy"})
        _, events = self.call(FaultKind.TIMEOUT_AFTER_EFFECT, lambda **_: {"id": "refund-1"}, redact=("id",))
        self.assertEqual(events[0].details, {"hidden": "result"})

    def test_a_partial_write_needs_a_hook_that_ran(self) -> None:
        def refuses(*_: Any) -> None:
            raise ToolError("refused", "no recipient")

        got, events = self.call(FaultKind.PARTIAL_WRITE, lambda **_: {"id": "whole"}, refuses)
        self.assertEqual((got, events), ({"id": "whole"}, []))

        async def later(*_: Any) -> None: ...

        with self.assertRaisesRegex(FaultPlanError, "hook is async"):
            self.call(FaultKind.PARTIAL_WRITE, lambda **_: {}, later)

        def part(*_: Any) -> None:
            raise ToolError("partial_write", "one of two")

        for hook in (part, lambda *_: None):
            got, events = self.call(FaultKind.PARTIAL_WRITE, lambda **_: self.fail("it ran"), hook)
            self.assertEqual((got.code, events[0].executions), ("partial_write", 1))

    def test_each_call_to_a_broken_tool_is_marked(self) -> None:
        tool = Tool(definition("state", SideEffectKind.WRITE), lambda **_: {"key": "a"})
        log = Log()
        chain = Chain(FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.CRASH_AFTER_EFFECT, "state"),)), log))
        for call_id in ("call-1", "call-2"):
            with self.assertRaises(ToolProcessCrashed):
                chain.call(invocation(tool, call_id))
        self.assertEqual([(e.call_id, e.executions) for e in log.events], [("call-1", 1), ("call-2", 0)])
        self.assertEqual(log.events[1].details, {"hidden": "tool", "since_call_id": "call-1"})


EVERY_FAULT = tuple(dict.fromkeys(fault for faults in FAULT_MATRIX.values() for fault in faults))


class CancelledTest(unittest.TestCase):
    """What stops the program goes through as it is, and the tool does not run again."""

    def test_an_async_call_that_is_cancelled_in_the_tool(self) -> None:
        async def case(fault: FaultKind) -> tuple[bool, int, list[int]]:
            started, runs = asyncio.Event(), 0

            async def write(**_: Any) -> dict[str, Any]:
                nonlocal runs
                runs += 1
                started.set()
                await asyncio.sleep(30)
                return {}

            tool, log = Tool(definition("write", SideEffectKind.WRITE), write), Log()
            layer = FaultLayer(FaultPlan(1, (FaultSpec("f", fault, "write", times=2),)), log, VirtualClock())
            task = asyncio.create_task(Chain(layer).acall(invocation(tool)))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            return task.cancelled(), runs, [event.executions for event in log.events]

        for fault in EVERY_FAULT:
            if fault in STOPPED | {FaultKind.PARTIAL_WRITE, FaultKind.STALE_RESULT}:
                continue  # the tool does not run, or the fault is not for a write
            with self.subTest(fault):
                marks = [1] if fault is FaultKind.SLOW else []
                self.assertEqual(asyncio.run(case(fault)), (True, 1, marks))

    def test_a_sync_tool_that_is_interrupted(self) -> None:
        for stop in (KeyboardInterrupt, SystemExit):
            for fault in EVERY_FAULT:
                if fault in STOPPED | {FaultKind.STALE_RESULT}:
                    continue
                runs = []

                def write(*_: Any, stop: Any = stop, runs: Any = runs, **__: Any) -> None:
                    runs.append(1)
                    raise stop

                tool = Tool(definition("write", SideEffectKind.WRITE), write, write_part=write)
                plan = FaultPlan(1, (FaultSpec("f", fault, "write", times=2),))
                with self.subTest(fault, stop=stop), self.assertRaises(stop):
                    Chain(FaultLayer(plan, Log(), VirtualClock())).call(invocation(tool))
                self.assertEqual(len(runs), 1)

    def test_a_delivery_that_was_made_twice_is_marked_even_if_the_second_is_cancelled(self) -> None:
        runs: list[int] = []

        def write(**_: Any) -> dict[str, Any]:
            runs.append(1)
            if len(runs) == 2:
                raise KeyboardInterrupt
            return {}

        tool, log = Tool(definition("write", SideEffectKind.WRITE), write), Log()
        plan = FaultPlan(1, (FaultSpec("f", FaultKind.DUPLICATE_DELIVERY, "write"),))
        with self.assertRaises(KeyboardInterrupt):
            Chain(FaultLayer(plan, log)).call(invocation(tool))
        self.assertEqual([event.executions for event in log.events], [2])

    def test_a_slow_answer_that_nobody_waited_for(self) -> None:
        async def case() -> list[Any]:
            log = Log()
            plan = FaultPlan(1, (FaultSpec("f", FaultKind.SLOW, "lookup", settings={"delay_ms": 60_000}),))
            tool = Tool(definition(), lambda **_: self.fail("it ran"))
            task = asyncio.create_task(Chain(FaultLayer(plan, log)).acall(invocation(tool)))
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return log.events

        event = asyncio.run(case())[0]
        self.assertEqual((event.executions, event.phase), (0, FaultPhase.BEFORE_EFFECT))


class OutOfOrderTest(unittest.TestCase):
    """Two calls that run at the same time get each other's results. Nothing waits for a time to pass."""

    def layer(self, times: int = 2) -> tuple[FaultLayer, Log]:
        log = Log()
        plan = FaultPlan(1, (FaultSpec("f", FaultKind.OUT_OF_ORDER, "lookup", times=times),))
        return FaultLayer(plan, log), log

    def test_two_async_calls_swap_their_results(self) -> None:
        async def lookup(key: str) -> dict[str, Any]:
            for _ in range(5 if key == "call-2" else 1):
                await asyncio.sleep(0)
            return {"key": key, "value": 1}

        async def run() -> list[Any]:
            tool = Tool(definition(), lookup)
            return await asyncio.gather(*(chain.acall(invocation(tool, f"call-{i}")) for i in (1, 2)))

        layer, log = self.layer()
        chain = Chain(layer)
        self.assertEqual([result["key"] for result in asyncio.run(run())], ["call-2", "call-1"])
        found = {event.call_id: event.details["partner_call_id"] for event in log.events}
        self.assertEqual(found, {"call-1": "call-2", "call-2": "call-1"})
        self.assertEqual({event.executions for event in log.events}, {1})

    def test_two_threads_swap_their_results(self) -> None:
        together = threading.Barrier(2)

        def lookup(key: str) -> dict[str, Any]:
            together.wait(10)
            return {"key": key, "value": 1}

        layer, log = self.layer()
        tool, chain, got = Tool(definition(), lookup), Chain(layer), {}
        threads = [
            threading.Thread(target=lambda c=c: got.update({c: chain.call(invocation(tool, c))["key"]}))
            for c in ("call-1", "call-2")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(got, {"call-1": "call-2", "call-2": "call-1"})
        self.assertEqual(len(log.events), 2)

    def test_calls_in_a_row_are_not_swapped_and_not_marked(self) -> None:
        layer, log = self.layer()
        tool, chain = Tool(definition(), lambda key: {"key": key, "value": 1}), Chain(layer)
        for call_id in ("call-1", "call-2"):
            self.assertEqual(chain.call(invocation(tool, call_id))["key"], call_id)
        self.assertEqual((log.events, len(layer.report().unfired)), ([], 1))

    def test_no_swap_without_two_different_results(self) -> None:
        """The partner fails, is cancelled while it waits or runs, or has the same result."""

        async def case(ends: str) -> tuple[list[Any], Log]:
            go = asyncio.Event()

            async def lookup(key: str) -> dict[str, Any]:
                await asyncio.sleep(0)  # so that the second call starts before the first ends
                if key == "call-2":
                    await go.wait()
                    if ends == "fails":
                        raise ToolError("not_found", "no such key")
                return {"key": "same" if ends == "same" else key, "value": 1}

            layer, log = self.layer()
            chain, tool = Chain(layer), Tool(definition(), lookup)
            calls = [asyncio.create_task(chain.acall(invocation(tool, f"call-{i}"))) for i in (1, 2)]
            for _ in range(5):
                await asyncio.sleep(0)
            self.assertFalse(calls[0].done(), "it waits for the call that still runs")
            if ends == "first is cancelled":
                calls[0].cancel()
            if ends == "second is cancelled":
                calls[1].cancel()
            go.set()
            results = await asyncio.gather(*calls, return_exceptions=True)
            return [r["key"] if isinstance(r, dict) else type(r) for r in results], log

        for ends, expected in (
            ("fails", ["call-1", ToolError]),
            ("first is cancelled", [asyncio.CancelledError, "call-2"]),
            ("second is cancelled", ["call-1", asyncio.CancelledError]),
            ("same", ["same", "same"]),
        ):
            with self.subTest(ends):
                results, log = asyncio.run(case(ends))
                self.assertEqual((results, log.events), (expected, []))

    def test_a_call_inside_another_does_not_wait_for_it(self) -> None:
        def lookup(key: str) -> dict[str, Any]:
            inner = chain.call(invocation(tool, "call-2"))["key"] if key == "call-1" else None
            return {"key": key, "value": 1, "inner": inner}

        layer, log = self.layer()
        chain, tool = Chain(layer), Tool(definition(), lookup)
        self.assertEqual(chain.call(invocation(tool, "call-1"))["inner"], "call-2")
        self.assertEqual(log.events, [])


class DocsTest(unittest.TestCase):
    page = (Path(__file__).parent.parent / "docs" / "faults.md").read_text(encoding="utf-8")

    def rows(self, heading: str) -> dict[str, str]:
        part = self.page.split(f"\n## {heading}\n")[1].split("\n## ")[0]
        found = (re.match(r"\| `(\w+)` \| (.*)", line) for line in part.splitlines())
        return {row[1]: row[2] for row in found if row}

    def test_the_page_has_every_fault_and_who_it_is_for(self) -> None:
        rows = self.rows("The faults")
        self.assertEqual(rows.keys(), {fault.value for fault in EVERY_FAULT})
        for fault in EVERY_FAULT:
            kinds = [kind for kind, faults in FAULT_MATRIX.items() if fault in faults]
            start = {4: "Any", 3: "Write", 1: "`read`"}[len(kinds)]
            self.assertTrue(rows[fault.value].startswith(start), fault)

    def test_the_page_has_every_code_and_the_faults_raise_no_other(self) -> None:
        rows = self.rows("What the errors mean")
        self.assertEqual({c: r.split("`")[1] for c, r in rows.items()}, {c: m.value for c, m in FAULT_ERRORS.items()})

        def part(*_: Any) -> None:
            raise ToolError("partial_write", "some")

        codes = set()
        for fault in EVERY_FAULT:
            settings = {"wait_ms": 1} if fault is FaultKind.NEVER_RETURNS else {}
            plan = FaultPlan(1, (FaultSpec("f", fault, "write", settings=settings),))
            tool = Tool(definition("write", SideEffectKind.WRITE), lambda **_: {"key": "a"}, write_part=part)
            try:
                Chain(FaultLayer(plan, Log(), VirtualClock())).call(invocation(tool))
            except Exception as error:  # noqa: BLE001 - it is what the agent gets
                codes.add(error_code(error))
        self.assertEqual(codes, set(FAULT_ERRORS))


if __name__ == "__main__":
    unittest.main()
