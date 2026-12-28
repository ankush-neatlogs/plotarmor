"""The chain with the smallest layers that show each contract. The real ones have their own tests."""

from __future__ import annotations

import asyncio
import random
import unittest
from typing import Any

from plotarmor.chain import Chain
from plotarmor.interfaces import Flow, Invocation, Next, Tool, ToolTimeout, error_code
from plotarmor.schema import (
    AgentVersion,
    ErrorInfo,
    ExternalAction,
    FaultApplied,
    FaultKind,
    FaultPlan,
    FaultSpec,
    Mode,
    Payload,
    Plane,
    ResultStatus,
    RunContext,
    SideEffectKind,
    ToolCall,
    ToolDef,
    ToolResult,
)

REFUND = ToolDef(
    name="create_refund",
    version="1",
    input_schema={
        "type": "object",
        "properties": {"order_id": {"type": "string"}, "amount_minor": {"type": "integer"}},
        "required": ["order_id", "amount_minor"],
    },
    side_effect=SideEffectKind.IRREVERSIBLE,
    timeout_ms=1_000,
    identity_fields=("order_id",),
    content_fields=("amount_minor",),
)
PLAN = FaultPlan(seed=7, faults=(FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund"),))


def context(plane: Plane = Plane.BUILD) -> RunContext:
    agent = AgentVersion("refund-agent", "1")
    return RunContext("org-demo", "project-demo", "run-1", agent, plane, Mode.GUARD, task_id="ticket-1")


class Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def handle(self, call: Invocation) -> Flow:
        tool = call.tool.definition
        self.events.append(ToolCall(call.call_id, tool.name, tool.version, Payload.of(call.arguments)))
        try:
            result = yield Next(call)
        except BaseException as exc:
            status = ResultStatus.TIMEOUT if error_code(exc) == "timeout" else ResultStatus.ERROR
            error = ErrorInfo(error_code(exc), str(exc))
            self.events.append(ToolResult(call.call_id, status, 0, error=error))
            raise
        self.events.append(ToolResult(call.call_id, ResultStatus.OK, 0, Payload.of(result)))
        return result


class RememberingShield:
    """Not a Shield: it only shows where one sits. It knows an effect by looking at the ledger."""

    def __init__(self, ledger: list[Any]) -> None:
        self.ledger = ledger
        self.claimed: set[str] = set()

    def handle(self, call: Invocation) -> Flow:
        key = ExternalAction.of(call.context, call.tool.definition, dict(call.arguments)).key
        if key in self.claimed:
            return self.ledger[0]
        self.claimed.add(key)
        return (yield Next(call))


class Faults:
    def __init__(self, plan: FaultPlan, recorder: Recorder) -> None:
        self.plan, self.recorder, self.seen = plan, recorder, 0
        self.rng = random.Random(plan.seed)

    def handle(self, call: Invocation) -> Flow:
        self.seen += 1
        spec = self.plan.faults[0]
        result = yield Next(call)
        if self.seen != spec.on_call:
            return result
        self.recorder.events.append(FaultApplied(spec.fault_id, call.call_id, spec.fault, executions=1))
        raise ToolTimeout("no response within 1000 ms")


class ChainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger: list[Any] = []
        self.recorder = Recorder()

    def create_refund(self, order_id: str, amount_minor: int) -> dict[str, Any]:
        self.ledger.append({"id": f"refund-{len(self.ledger) + 1}", "order_id": order_id})
        return self.ledger[-1]

    async def create_refund_async(self, order_id: str, amount_minor: int) -> dict[str, Any]:
        await asyncio.sleep(0)
        return self.create_refund(order_id, amount_minor)

    def invocation(self, call_id: str, function: Any = None, plane: Plane = Plane.BUILD) -> Invocation:
        function = function or self.create_refund
        arguments = {"order_id": "order-1", "amount_minor": 5_000}
        tool = Tool(REFUND, function)
        return Invocation(context(plane), tool, call_id, arguments, lambda: function(**arguments))

    def agent(self, chain: Chain) -> Any:
        """Tries once more after a timeout, as many agents do."""
        try:
            return chain.call(self.invocation("call-1"))
        except ToolTimeout:
            return chain.call(self.invocation("call-2"))

    def test_two_refunds_without_the_shield_and_one_with_it(self) -> None:
        self.agent(Chain(self.recorder, faults=Faults(PLAN, self.recorder)))
        self.assertEqual(len(self.ledger), 2)

        self.ledger.clear()
        shield = RememberingShield(self.ledger)
        result = self.agent(Chain(self.recorder, shield, Faults(PLAN, self.recorder)))
        self.assertEqual([result], self.ledger)

    def test_records_what_the_agent_saw_and_what_the_tool_did(self) -> None:
        self.agent(Chain(self.recorder, RememberingShield(self.ledger), Faults(PLAN, self.recorder)))
        kinds = [event.kind for event in self.recorder.events]
        self.assertEqual(kinds, ["tool_call", "fault_applied", "tool_result", "tool_call", "tool_result"])
        self.assertEqual(self.recorder.events[1].executions, 1)
        self.assertIs(self.recorder.events[2].status, ResultStatus.TIMEOUT)

    def test_a_call_is_on_record_before_the_tool_runs(self) -> None:
        def killed(**_: Any) -> None:
            self.assertEqual([event.kind for event in self.recorder.events], ["tool_call"])
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            Chain(self.recorder).call(self.invocation("call-1", killed))

    def test_async_and_parallel_calls_use_the_same_layers(self) -> None:
        async def both() -> list[Any]:
            chain = Chain(self.recorder)
            calls = (self.invocation(f"call-{i}", self.create_refund_async) for i in (1, 2))
            return await asyncio.gather(*(chain.acall(call) for call in calls))

        self.assertEqual(asyncio.run(both()), self.ledger)
        self.assertEqual(len(self.recorder.events), 4)

    def test_returns_and_raises_the_tools_own_objects(self) -> None:
        marker, chain = object(), Chain(self.recorder)
        self.assertIs(chain.call(self.invocation("call-1", lambda **_: marker)), marker)
        for error in (ValueError("no"), StopIteration(3)):

            def fails(error: BaseException = error, **_: Any) -> None:
                raise error

            with self.assertRaises(type(error)) as caught:
                chain.call(self.invocation("call-2", fails))
            self.assertIs(caught.exception, error)

    def test_a_sync_tool_that_stops_an_iteration_in_an_async_agent(self) -> None:
        """Python turns a StopIteration that leaves a coroutine into a RuntimeError. The layers must see
        the error of the tool all the same: it can be one that is known to have no effect."""
        error = StopIteration(3)

        def fails(**_: Any) -> None:
            raise error

        with self.assertRaises(RuntimeError) as caught:
            asyncio.run(Chain(self.recorder).acall(self.invocation("call-1", fails)))
        self.assertIs(caught.exception.__cause__, error)
        self.assertEqual(self.recorder.events[-1].error.code, "StopIteration")

    def test_a_cancelled_call_is_recorded(self) -> None:
        async def cancel() -> None:
            async def hangs(**_: Any) -> None:
                await asyncio.sleep(60)

            task = asyncio.create_task(Chain(self.recorder).acall(self.invocation("call-1", hangs)))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(cancel())
        self.assertEqual(self.recorder.events[-1].error.code, "CancelledError")

    def test_a_shield_cannot_work_off_the_record(self) -> None:
        with self.assertRaisesRegex(ValueError, "on record"):
            Chain(None, RememberingShield(self.ledger))

    def test_refuses_faults_in_production(self) -> None:
        chain = Chain(self.recorder, faults=Faults(PLAN, self.recorder))
        with self.assertRaisesRegex(RuntimeError, "production"):
            chain.call(self.invocation("call-1", plane=Plane.PRODUCTION))
        self.assertEqual(self.ledger, [])


if __name__ == "__main__":
    unittest.main()
