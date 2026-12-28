"""CORE-002 and IDEM-013: observe mode never changes a call, and guard mode only a repeated write.

The Shield here is a small fake with the interface of the real one, which has its own tests.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import types
from collections.abc import Callable
from typing import Any
from unittest import mock

from plotarmor.faults import FaultLayer
from plotarmor.interfaces import Do, Flow, Invocation, Next, Sleep, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import (
    Decision,
    ExternalAction,
    FaultApplied,
    FaultKind,
    FaultPlan,
    FaultSpec,
    Mode,
    ResultStatus,
    ShieldDecision,
)
from tests.runtime_support import BrokenEvents, HangingEvents, RuntimeCase


class FakeClaims:
    """`claim` returns the call and the result of an earlier write, or None."""

    def __init__(self) -> None:
        self.done: dict[str, list[Any]] = {}
        self.before: Callable[[str], None] = lambda method: None

    def claim(self, action: ExternalAction, attempt: Any, now_ms: int) -> Any:
        self.before("claim")
        earlier = self.done.get(action.key)
        self.done.setdefault(action.key, [attempt, None])
        return earlier

    def finish(self, record: Any, state: Any, at_ms: int, **rest: Any) -> bool:
        self.before("finish")
        self.done[record][1] = rest["result"]
        return True


class FakeShield:
    def __init__(self, store: Any, log: Any) -> None:
        self.store, self.log = store, log

    def handle(self, call: Invocation) -> Flow:
        action = ExternalAction.of(call.context, call.tool.definition, dict(call.arguments))
        earlier = self.store.claim(action, call.call_id, 0)
        enforced = call.context.mode is Mode.GUARD
        decision = Decision.REPLAY if earlier else Decision.RUN
        self.log.record(ShieldDecision(call.call_id, decision, enforced, "fake", action.key, 1))
        if earlier and enforced:
            return earlier[1]
        result = yield Next(call)
        self.store.finish(action.key, "done", 0, result=result)
        return result


def shield_that(handle: Callable[[Invocation], Flow]) -> type:
    return type("Shield", (), {"__init__": lambda self, *_: None, "handle": staticmethod(handle)})


class FakeFaults(FaultLayer):
    def __init__(self, plan: FaultPlan, log: Any) -> None:
        super().__init__(plan, log)
        self.left = 1

    def handle(self, call: Invocation) -> Flow:
        result = yield Next(call)
        if not self.left:
            return result
        self.left = 0
        self.log.record(FaultApplied("fault-1", call.call_id, FaultKind.TIMEOUT_AFTER_EFFECT, 1))
        raise ToolTimeout("no response")


class ModeCase(RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.claims = FakeClaims()
        self.ledger: list[dict[str, Any]] = []
        self.use(FakeShield)

    def use(self, shield: Any) -> None:
        modules = {
            "plotarmor.shield": types.SimpleNamespace(Shield=shield),
            "plotarmor.faults": types.SimpleNamespace(FaultLayer=FakeFaults),
        }
        patch = mock.patch.dict(sys.modules, modules)
        patch.start()
        self.addCleanup(patch.stop)

    def refunds(self, mode: str, **settings: Any) -> tuple[Armor, Any]:
        settings.setdefault("actions", self.claims)
        failing = settings.pop("on_shield_failure", "refuse")
        armor = self.make(mode=mode, **settings)

        @armor.tool(
            side_effect="irreversible",
            identity_fields=("order_id",),
            content_fields=("amount",),
            timeout_ms=1000,
            on_shield_failure=failing,
        )
        def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
            if order_id == "order-bad":
                raise ValueError("no such order")
            self.ledger.append({"refund_id": f"refund-{len(self.ledger) + 1}", "order_id": order_id})
            return self.ledger[-1]

        return armor, create_refund

    def decisions(self) -> list[tuple[str, bool]]:
        return [(body.decision.value, body.enforced) for body in self.bodies("shield_decision")]


class GuardTest(ModeCase):
    def test_guard_stops_the_repeat_and_nothing_else(self) -> None:
        armor, refund = self.refunds("guard")
        look = armor.tool(lambda order_id: order_id, name="look", side_effect="read")
        with armor.run(task_id="ticket-1"):
            first = refund("order-1")
            self.assertIs(refund("order-1", 50), first)  # the default written out is the same write
            refund("order-2")
            self.assertEqual((look("order-1"), look("order-1")), ("order-1", "order-1"))
        self.assertEqual([item["order_id"] for item in self.ledger], ["order-1", "order-2"])
        self.assertEqual(self.decisions(), [("run", True), ("replay", True), ("run", True)])
        kinds = self.kinds()[1:4]
        self.assertEqual(kinds, ["tool_call", "shield_decision", "tool_result"])

    def test_observe_shows_the_repeat_and_lets_it_through(self) -> None:
        armor, refund = self.refunds("observe")
        with armor.run(task_id="ticket-1"):
            self.assertIsNot(refund("order-1"), refund("order-1"))
        self.assertEqual(len(self.ledger), 2)
        self.assertEqual(self.decisions(), [("run", False), ("replay", False)])

    def test_a_sub_agent_is_guarded_with_the_claims_of_its_parent(self) -> None:
        armor, refund = self.refunds("guard")
        helper = Armor("helper", "1", events=self.store)
        with armor.run(task_id="ticket-1"):
            first = refund("order-1")
            with helper.run() as child:
                self.assertIs(child.context.mode, Mode.GUARD)
                self.assertIs(refund("order-1"), first)
        self.assertEqual(len(self.ledger), 1)

    def test_a_call_outside_a_run_is_not_protected_and_says_so(self) -> None:
        _, refund = self.refunds("guard")
        with self.assertLogs("plotarmor", logging.WARNING):
            refund("order-1")
            refund("order-1")
        self.assertEqual(len(self.ledger), 2)
        self.assertEqual(self.decisions(), [("unprotected", False)] * 2)

    def test_guard_needs_a_store(self) -> None:
        with self.assertRaisesRegex(ValueError, "guard mode needs"):
            self.make(mode="guard")

    def test_the_tools_own_refusal_is_not_the_shields(self) -> None:
        def inner() -> None:
            raise WriteRefused("refuse_conflict", "of a sub-agent")

        armor, _ = self.refunds("guard")
        tool = armor.tool(inner, side_effect="read")
        with armor.run(), self.assertRaises(WriteRefused):
            tool()
        self.assertIs(self.bodies("tool_result")[0].status, ResultStatus.ERROR)

    def test_faults_sit_between_the_shield_and_the_tool(self) -> None:
        plan = FaultPlan(1, (FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund"),))
        armor, refund = self.refunds("observe", plane="build")
        with armor.run(faults=plan), self.assertRaises(ToolTimeout):
            refund("order-1")
        self.assertEqual(len(self.ledger), 1)
        self.assertEqual(self.kinds()[1:5], ["tool_call", "shield_decision", "fault_applied", "tool_result"])
        with self.assertRaisesRegex(ValueError, "faults are for tests"):
            self.refunds("observe")[0].run(faults=plan)


def raises_first(call: Invocation) -> Flow:
    raise OSError("claims are gone")
    yield


def raises_last(call: Invocation) -> Flow:
    yield Next(call)
    raise OSError("claims are gone")


def hides_the_error(call: Invocation) -> Flow:
    try:
        yield Next(call)
    except ValueError:
        return "all good"


def replaces(call: Invocation) -> Flow:
    yield Next(call)
    return "something else"


def refuses(call: Invocation) -> Flow:
    raise WriteRefused("refuse_conflict", "no")
    yield


def answers(call: Invocation) -> Flow:
    return "an old answer"
    yield


def waits(call: Invocation) -> Flow:
    yield Sleep(60)
    return (yield Next(call))


def reads(call: Invocation) -> Flow:
    yield Do(time.sleep, (60,))
    return (yield Next(call))


def repeats(call: Invocation) -> Flow:
    yield Next(call)
    return (yield Next(call))


class ObserveTest(ModeCase):
    def check(self, armor: Armor, refund: Any) -> None:
        """The agent gets exactly what the tool did, and quickly."""
        started = time.monotonic()
        count = len(self.ledger)
        with armor.run(task_id="ticket-1") as run:
            self.assertIs(refund("order-1"), self.ledger[-1])
            self.assertIs(refund("order-1"), self.ledger[-1])
            with self.assertRaisesRegex(ValueError, "no such order"):
                refund("order-bad")
            self.assertEqual(len(self.ledger), count + 2)
            self.lost = run.lost_events
        self.assertLess(time.monotonic() - started, 5)

    def test_no_shield_can_change_a_call(self) -> None:
        shields = (
            raises_first,
            raises_last,
            hides_the_error,
            replaces,
            refuses,
            answers,
            waits,
            reads,
            repeats,
        )
        for handle in shields:
            with self.subTest(handle.__name__):
                self.use(shield_that(handle))
                self.check(*self.refunds("observe"))
        self.assertIn(("shield_failed", False), self.decisions())
        self.assertNotIn(True, [enforced for _, enforced in self.decisions()])

    def test_a_claim_store_that_raises_or_hangs(self) -> None:
        def raises(method: str) -> None:
            raise OSError("disk full")

        go = threading.Event()
        self.addCleanup(go.set)
        for before in (raises, lambda method: go.wait(30)):
            self.claims.before = before
            self.check(*self.refunds("observe", store_timeout=0.05))
        self.assertEqual(set(self.decisions()), {("shield_failed", False)})

    def test_an_event_store_that_is_full(self) -> None:
        self.store = BrokenEvents()
        with self.assertLogs("plotarmor", logging.WARNING) as logs:
            self.check(*self.refunds("observe", actions=None))
            with self.make().run() as run:
                self.assertEqual(run.read_effects().tools, ())
        self.assertEqual(self.lost, 6)
        self.assertEqual(len(logs.output), 2)  # one for each run

    def test_an_event_store_that_hangs(self) -> None:
        for free in (0, 2):
            with self.subTest(free=free), self.assertLogs("plotarmor", logging.WARNING):
                self.store = HangingEvents(free)
                self.addCleanup(self.store.go.set)
                started = time.monotonic()
                self.check(*self.refunds("observe", actions=None, store_timeout=0.2))
                # It waits for the store once, not for each event.
                self.assertLess(time.monotonic() - started, 1)

    def test_an_async_agent_with_broken_stores(self) -> None:
        self.store = BrokenEvents()
        self.use(shield_that(raises_first))
        armor, refund = self.refunds("observe")

        async def refund_later(order_id: str) -> Any:
            await asyncio.sleep(0)
            return refund.__wrapped__(order_id)

        tool = armor.tool(refund_later, side_effect="write")

        async def agent() -> list[Any]:
            with armor.run():
                return await asyncio.gather(tool("order-1"), tool("order-2"))

        with self.assertLogs("plotarmor", logging.WARNING):
            self.assertEqual(asyncio.run(agent()), self.ledger)


class LostEventsTest(RuntimeCase):
    def run_with(self, store: Any) -> list[Any]:
        self.store = store
        armor = self.make()
        echo = armor.tool(lambda n: n, name="echo")
        with self.assertLogs("plotarmor", logging.WARNING), armor.run():
            for n in range(3):
                self.assertEqual(echo(n), n)
        self.assertEqual([event.seq for event in store.events], list(range(1, len(store.events) + 1)))
        return self.bodies()

    def test_a_lost_event_is_counted_and_leaves_no_gap(self) -> None:
        bodies = self.run_with(BrokenEvents({3, 6}))
        self.assertEqual(len(bodies), 6)
        self.assertEqual(bodies[-1].lost_events, 2)

    def test_a_start_that_failed_is_stored_later(self) -> None:
        bodies = self.run_with(BrokenEvents({1, 2}))
        self.assertEqual([body.kind for body in bodies[:2]], ["run_started", "tool_result"])
        self.assertEqual(bodies[-1].lost_events, 1)

    def test_an_event_that_was_stored_before_the_error_is_not_lost(self) -> None:
        for on in ({1}, {3}, {7}, {2, 3}):
            with self.subTest(on):
                bodies = self.run_with(BrokenEvents(on, after=True))
                self.assertEqual(len(bodies), 8)
                self.assertEqual(bodies[-1].lost_events, 0)

    def test_the_end_does_not_wait_again(self) -> None:
        self.store = HangingEvents(1)
        self.addCleanup(self.store.go.set)
        armor = self.make(store_timeout=0.05)
        echo = armor.tool(lambda n: n, name="echo")
        with self.assertLogs("plotarmor", logging.WARNING), armor.run():
            echo(1)
            armor._patience.seconds = 600  # a second wait would not end
        self.assertEqual(self.kinds(), ["run_started"])

    def test_a_store_that_recovers(self) -> None:
        self.store = HangingEvents(2)
        armor = self.make(store_timeout=0.05)
        echo = armor.tool(lambda n: n, name="echo")
        with self.assertLogs("plotarmor", logging.WARNING), armor.run() as run:
            echo(1)  # its result is late, and stored in the end
            echo(2)  # lost
            self.assertEqual(run.lost_events, 3)
            self.store.go.set()
            while len(self.store.events) < 3:
                time.sleep(0.001)
            echo(3)
        self.assertEqual(self.bodies()[-1].lost_events, 2)
        self.assertEqual([call.arguments.value["n"] for call in self.bodies("tool_call")], [1, 3])

    def test_a_run_id_that_is_taken(self) -> None:
        with self.armor.run(run_id="run-1"):
            pass
        before = list(self.store.events)
        with self.assertLogs("plotarmor", logging.WARNING) as logs, self.armor.run(run_id="run-1") as run:
            run.final("hello")
        self.assertIn("already has the id", logs.output[0])
        self.assertEqual((run.lost_events, self.store.events), (2, before))


class GuardFailureTest(ModeCase):
    def test_the_setting_of_the_tool_applies_before_the_write(self) -> None:
        self.use(shield_that(raises_first))
        armor, refund = self.refunds("guard")
        look = armor.tool(lambda: 1, name="look", side_effect="read")
        with armor.run():
            with self.assertRaisesRegex(WriteRefused, "Do not try again") as caught:
                refund("order-1")
            self.assertEqual(look(), 1)
        self.assertEqual((caught.exception.code, self.ledger), ("shield_failed", []))
        self.assertIs(self.bodies("tool_result")[0].status, ResultStatus.REFUSED)
        armor, refund = self.refunds("guard", on_shield_failure="allow")
        with armor.run():
            self.assertIs(refund("order-1"), self.ledger[0])
        self.assertEqual(self.decisions(), [("shield_failed", True), ("shield_failed", False)])

    def test_after_the_write_the_agent_gets_the_answer(self) -> None:
        for handle in (raises_last, replaces, repeats):
            with self.subTest(handle.__name__):
                self.use(shield_that(handle))
                armor, refund = self.refunds("guard")
                with armor.run():
                    self.assertIs(refund("order-1"), self.ledger[-1])
        self.assertEqual(len(self.ledger), 3)

    def test_a_refusal_and_an_answer_of_the_shield_count(self) -> None:
        self.use(shield_that(refuses))
        armor, refund = self.refunds("guard")
        with armor.run(), self.assertRaisesRegex(WriteRefused, "no"):
            refund("order-1")
        self.use(shield_that(answers))
        armor, refund = self.refunds("guard")
        with armor.run():
            self.assertEqual(refund("order-1"), "an old answer")
        self.assertEqual(self.ledger, [])

    def test_the_shield_may_read_and_wait_before_it_decides(self) -> None:
        found: list[Any] = []

        def looks(call: Invocation) -> Flow:
            found.append((yield Do(lambda: "effect")))
            yield Sleep(0.001)
            return (yield Next(call))

        self.use(shield_that(looks))
        armor, refund = self.refunds("guard")

        async def send(to: str) -> str:
            return to

        tool = armor.tool(send, side_effect="write")
        with armor.run():
            self.assertIs(refund("order-1"), self.ledger[0])
            self.assertEqual(asyncio.run(tool("a")), "a")
        self.assertEqual(found, ["effect", "effect"])

    def test_a_call_that_is_cancelled_while_the_shield_waits(self) -> None:
        self.use(shield_that(waits))
        armor, _ = self.refunds("guard")
        ran = []

        async def send(to: str) -> None:
            ran.append(to)

        tool = armor.tool(send, side_effect="write")

        async def agent() -> None:
            with armor.run():
                await asyncio.wait_for(tool("a"), 0.01)

        with self.assertRaises(TimeoutError):
            asyncio.run(agent())
        self.assertEqual(ran, [])
        self.assertIs(self.bodies("tool_result")[0].status, ResultStatus.CANCELLED)

    def test_work_that_has_not_ended_is_not_stored_as_done(self) -> None:
        armor, _ = self.refunds("guard")

        async def later() -> str:
            return "sent"

        send = armor.tool(
            lambda to: later(), name="send", side_effect="write", identity_fields=("to",), timeout_ms=1
        )
        with armor.run():
            self.assertEqual(asyncio.run(send("a")), "sent")
        self.assertEqual([result for _, result in self.claims.done.values()], [None])
