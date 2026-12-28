from __future__ import annotations

import asyncio
import threading
import unittest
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
from plotarmor.interfaces import Invocation, Tool, ToolTimeout
from plotarmor.schema import (
    AgentVersion,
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

        tool = Tool(definition(), run)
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

    def test_stale_result_uses_an_earlier_real_result(self) -> None:
        values = iter((1, 2))
        tool = Tool(definition(), lambda **_: {"key": "a", "value": next(values)})
        log = Log()
        layer = FaultLayer(FaultPlan(1, (FaultSpec("f", FaultKind.STALE_RESULT, "lookup", on_call=2),)), log)
        self.assertEqual(Chain(layer).call(invocation(tool, "call-1"))["value"], 1)
        self.assertEqual(Chain(layer).call(invocation(tool, "call-2"))["value"], 1)
        self.assertEqual(log.events[-1].details["source_call_id"], "call-1")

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


if __name__ == "__main__":
    unittest.main()
