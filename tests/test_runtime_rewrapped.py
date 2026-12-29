"""ADAPT-014: a tool that is wrapped again is read back in the system that it was called on.

A test loop often makes a fresh fake system and wraps the same tool again. The run knew only the wrap
of its start, looked in the old system, and gave PASS to two real refunds.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import logging
import tempfile
import unittest
import weakref
from collections.abc import Callable
from itertools import product
from pathlib import Path
from typing import Any

from plotarmor.contract import Status, Verdict
from plotarmor.interfaces import ToolTimeout
from plotarmor.runtime import Armor, Handoff, SqliteEventStore
from plotarmor.runtime.runs import Run
from plotarmor.schema import EffectsBefore, EffectsRead

ASKED = [{"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 50}}]
SAYS = {"create_refund": "I refunded {amount} for {order_id}."}
OUTCOME = "outcome.requested_effects"
CASES = [*product(("build", "production"), (False, True))]


class System:
    """A fake payment system. `there` are refunds that other work made in it."""

    def __init__(self, armor: Armor, is_async: bool, there: int = 0, key: str | None = "key") -> None:
        self.refunds = [
            {"refund_id": f"old-{i}", "order_id": "order-1", "amount": 50, "key": f"old-{i}"} for i in range(there)
        ]
        self.lose = False
        reasons = dict.fromkeys(("auth", "pagination", "rate_limits"), "It is a fake.")

        def create_refund(order_id: str, amount: int, key: str) -> dict[str, Any]:
            made = {"refund_id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount, "key": key}
            self.refunds.append(made)
            if self.lose:
                raise ToolTimeout("no response")
            return made

        def find(identity: Any) -> list[dict[str, Any]]:
            return [dict(refund) for refund in self.refunds if refund["order_id"] == identity["order_id"]]

        async def acreate_refund(order_id: str, amount: int, key: str) -> dict[str, Any]:
            return create_refund(order_id, amount, key)

        async def afind(identity: Any) -> list[dict[str, Any]]:
            return find(identity)

        self.wrap: Callable[[], Any] = lambda: armor.tool(
            acreate_refund if is_async else create_refund,
            name="create_refund", side_effect="irreversible", identity_fields="order_id", content_fields="amount",
            key_argument=key, effect_id_field="refund_id", timeout_ms=1000, not_applicable=reasons,
            read_back=afind if is_async else find,
        )  # fmt: skip
        self.refund = self.wrap()

    async def pay(self, key: str = "key-1", lose: bool = False) -> None:
        self.lose = lose
        try:
            answer = self.refund("order-1", 50, key)
            if asyncio.iscoroutine(answer):
                await answer
        except ToolTimeout:
            pass


class RewrappedTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.count = 0
        logging.getLogger("plotarmor").setLevel(logging.ERROR)
        self.addCleanup(logging.getLogger("plotarmor").setLevel, logging.NOTSET)

    def make(self, plane: str, **settings: Any) -> Armor:
        self.count += 1
        store = SqliteEventStore(self.folder / f"{self.count}.db")
        self.addCleanup(store.close)
        return Armor("desk", "1", events=store, plane=plane, **settings)

    def judge(self, armor: Armor, agent: Callable[[Run], Any], is_async: bool, **settings: Any) -> Any:
        async def whole() -> Run:
            async with armor.run(requests=ASKED, read_before=True, **settings) as run:
                await agent(run)
                run.usage("scripted", cost_usd=0.001)
                run.final("I refunded 50 for order-1.")
            if is_async:
                await run.aread_effects()
            return run

        run = asyncio.run(whole())
        self.run_ = run
        self.report = armor.check(run, says=SAYS, max_cost_usd=1, tool_cost_usd=0)
        self.status = {answer.check: answer.status for answer in self.report.answers}
        return self.report.verdict

    def test_wrapped_again_inside_the_run(self) -> None:
        for (plane, is_async), twice, mode in product(CASES, (False, True), ("observe", "guard")):
            with self.subTest(plane, is_async=is_async, twice=twice, mode=mode):
                actions = {"actions": self.folder / f"claims-{self.count}.db"} if mode == "guard" else {}
                armor = self.make(plane, mode=mode, **actions)
                old = System(armor, is_async)
                asyncio.run(old.pay("key-1"))  # by the run before, and just like the first refund of this one
                made = []

                async def agent(run: Run) -> None:
                    fresh = System(armor, is_async)
                    made.append(fresh)
                    await fresh.pay("key-1")
                    if twice:
                        await fresh.pay("key-2", lose=True)

                verdict = self.judge(armor, agent, is_async)
                real = len(made[0].refunds)
                self.assertEqual((real, len(old.refunds)), (2 if twice and mode == "observe" else 1, 1))
                self.assertIs(verdict, Verdict.BLOCK if real == 2 else Verdict.PASS, str(self.report))
                self.assertIs(self.status[OUTCOME], Status.NOT_MET if real == 2 else Status.MET)

    def test_wrapped_again_for_each_run(self) -> None:
        for plane, is_async in CASES:
            armor = self.make(plane)
            for twice in (False, True):
                with self.subTest(plane, is_async=is_async, twice=twice):
                    system = System(armor, is_async)

                    async def agent(run: Run) -> None:
                        await system.pay("key-1")
                        if twice:
                            await system.pay("key-2", lose=True)

                    self.assertIs(self.judge(armor, agent, is_async), Verdict.BLOCK if twice else Verdict.PASS)

    def test_two_systems_under_one_name_cannot_be_told_apart(self) -> None:
        for plane, is_async in CASES:
            for first in (0, 1):
                with self.subTest(plane, is_async=is_async, first=first):
                    armor = self.make(plane)
                    systems = [System(armor, is_async), System(armor, is_async)]

                    async def agent(run: Run) -> None:
                        await systems[first].pay("key-1")
                        await systems[1 - first].pay("key-2", lose=True)

                    self.assertIs(self.judge(armor, agent, is_async), Verdict.BLOCK)
                    self.assertIs(self.status[OUTCOME], Status.NOT_ASSESSED)
                    self.assertIs(self.status["idempotency.no_duplicate_actions"], Status.NOT_ASSESSED)
                    read = [e.body for e in armor.read(self.run_.id) if isinstance(e.body, EffectsRead)]
                    self.assertEqual({tool for body in read for tool in body.tools}, set())

    def test_the_same_functions_wrapped_twice_are_one_system(self) -> None:
        for plane, is_async in CASES:
            with self.subTest(plane, is_async=is_async):
                armor = self.make(plane)
                system = System(armor, is_async)

                async def agent(run: Run) -> None:
                    await system.pay("key-1")
                    system.refund = system.wrap()
                    await system.pay("key-2", lose=True)

                self.assertIs(self.judge(armor, agent, is_async), Verdict.BLOCK)
                self.assertIs(self.status[OUTCOME], Status.NOT_MET)

    def test_a_sub_agent_wraps_it_again(self) -> None:
        for (plane, is_async), by_handoff, both in product(CASES, (False, True), (False, True)):
            with self.subTest(plane, is_async=is_async, by_handoff=by_handoff, both=both):
                armor = self.make(plane)
                old = System(armor, is_async)

                async def agent(run: Run) -> None:
                    if both:
                        await old.pay("key-0")
                    fresh = System(armor, is_async)
                    handoff = Handoff.from_dict(run.delegate("helper").to_dict()) if by_handoff else None
                    async with armor.run(handoff=handoff):
                        await fresh.pay("key-1")
                        await fresh.pay("key-2", lose=True)

                self.assertIs(self.judge(armor, agent, is_async), Verdict.BLOCK)
                self.assertIs(self.status[OUTCOME], Status.NOT_ASSESSED if both else Status.NOT_MET)

    def test_a_sub_agent_of_a_sub_agent_that_is_gone(self) -> None:
        """The planner hands the work on and ends. Nothing holds its run when the worker calls the tool."""
        for (plane, is_async), nested in product(CASES, (False, True)):
            with self.subTest(plane, is_async=is_async, nested=nested):
                armor = self.make(plane)
                old = System(armor, is_async)
                asyncio.run(old.pay("key-1"))  # by the run before

                def planner(run: Run) -> tuple[dict[str, Any], Any]:
                    handoff = None if nested else Handoff.from_dict(run.delegate("planner").to_dict())
                    with armor.run(handoff=handoff) as middle:
                        return middle.delegate("worker").to_dict(), weakref.ref(middle)

                async def agent(run: Run) -> None:
                    handoff, middle = planner(run)
                    gc.collect()
                    self.assertIsNone(middle())
                    fresh = System(armor, is_async)
                    async with armor.run(handoff=Handoff.from_dict(handoff)):
                        await fresh.pay("key-1")
                        await fresh.pay("key-2", lose=True)

                self.assertIs(self.judge(armor, agent, is_async), Verdict.BLOCK, str(self.report))
                self.assertIs(self.status[OUTCOME], Status.NOT_MET)

    def test_two_runs_with_one_id_in_stores_of_their_own(self) -> None:
        for first in (True, False):
            with self.subTest(first=first):
                armor, other = self.make("production"), self.make("production")
                asyncio.run(System(armor, False).pay("key-1"))  # by the run before
                System(other, False)

                async def agent(run: Run) -> None:
                    fresh = System(armor, False)
                    async with armor.run(handoff=Handoff.from_dict(run.delegate("helper").to_dict())):
                        await fresh.pay("key-1")
                        await fresh.pay("key-2", lose=True)

                namesake = contextvars.copy_context()  # so that it is no run around the other one
                if first:
                    run = namesake.run(lambda: other.run(run_id="case-1").start())
                    self.assertIs(self.judge(armor, agent, False, run_id="case-1"), Verdict.BLOCK)
                else:

                    async def later(outer: Run) -> None:
                        namesake.run(lambda: other.run(run_id="case-1").start())
                        await agent(outer)

                    self.assertIs(self.judge(armor, later, False, run_id="case-1"), Verdict.BLOCK)
                self.assertIs(self.status[OUTCOME], Status.NOT_MET)
                if first:
                    namesake.run(run.end)

    def test_a_look_at_another_system_does_not_count(self) -> None:
        """The fresh system holds an old refund. Without a key, only the look before the run could tell
        that it is older. It looked in the other system, where nothing was."""
        for plane, is_async in CASES:
            for again in (False, True):
                with self.subTest(plane, is_async=is_async, again=again):
                    armor = self.make(plane)
                    first = System(armor, is_async, there=1, key=None)

                    async def agent(run: Run) -> None:
                        system = System(armor, is_async, there=1, key=None) if again else first
                        await asyncio.sleep(0.05)  # in production nobody waits for the look
                        await system.pay()

                    self.judge(armor, agent, is_async)
                    before = [e.body for e in armor.read(self.run_.id) if isinstance(e.body, EffectsBefore)]
                    self.assertEqual(len(before), 1)
                    self.assertIs(self.status[OUTCOME], Status.NOT_ASSESSED if again else Status.MET)

    def test_equal_systems_are_not_the_same_one(self) -> None:
        """Bound methods of two equal objects: `==` of the objects must not decide."""

        class Ledger(list):  # type: ignore[type-arg]
            def find(self, identity: Any) -> list[Any]:
                return [refund for refund in self if refund["order_id"] == identity["order_id"]]

        armor = self.make("production")
        ledgers = [Ledger(), Ledger()]

        def wrap(ledger: Ledger) -> Any:
            def create_refund(order_id: str, amount: int) -> dict[str, Any]:
                made = {"refund_id": f"refund-{id(ledger)}", "order_id": order_id, "amount": amount}
                ledger.append(made)
                return made

            return armor.tool(
                create_refund, side_effect="write", identity_fields="order_id", content_fields="amount",
                effect_id_field="refund_id", timeout_ms=9, read_back=ledger.find,
            )  # fmt: skip

        async def agent(run: Run) -> None:
            for ledger in ledgers:
                wrap(ledger)("order-1", 50)

        self.assertIs(self.judge(armor, agent, False), Verdict.BLOCK)
        self.assertIs(self.status[OUTCOME], Status.NOT_ASSESSED)

    def test_check_asks_for_an_async_reading_once(self) -> None:
        armor = self.make("production")
        system = System(armor, True, key=None)

        async def whole() -> Run:
            with armor.run(requests=ASKED) as run:
                await system.pay()
            return run

        run = asyncio.run(whole())
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "aread_effects"):
                armor.check(run)
        system.refunds.append({"refund_id": "refund-2", "order_id": "order-1"})  # no amount: the reading fails
        asyncio.run(run.aread_effects())
        self.assertIs(armor.check(run).verdict, Verdict.BLOCK)  # not proven, which is an answer too

    def test_check_asks_again_if_somebody_wrote_after_the_reading(self) -> None:
        armor = self.make("production")
        system = System(armor, True)

        async def whole() -> Run:
            with armor.run(requests=ASKED) as run:
                handoff = run.delegate("helper").to_dict()
            await run.aread_effects()
            await asyncio.sleep(0.01)  # between two runs only the time says what came first
            with armor.run(handoff=Handoff.from_dict(handoff)):  # as another process would
                await system.pay()
            return run

        run = asyncio.run(whole())
        report = armor.check(run)
        found = {finding.check: finding.status for finding in report.result.findings}
        self.assertIs(found[OUTCOME], Status.MET)  # the first reading held no refund: it asked again
        self.assertIs(report.verdict, Verdict.WARN)  # only the last message is missing

    def test_it_says_so_in_the_log(self) -> None:
        logging.getLogger("plotarmor").setLevel(logging.WARNING)
        armor = self.make("production")
        systems = [System(armor, False), System(armor, False)]

        async def agent(run: Run) -> None:
            for i in range(4):
                await systems[i % 2].pay(f"key-{i}")
            for i in range(20):  # a loop that wraps it for each call must not fill the memory
                await System(armor, False).pay(f"more-{i}")
            self.assertEqual(len(run._called["create_refund"]), 2)

        with self.assertLogs("plotarmor", "WARNING") as logs:
            self.judge(armor, agent, False)
        self.assertEqual(sum("was wrapped again during run" in line for line in logs.output), 1)


if __name__ == "__main__":
    unittest.main()
