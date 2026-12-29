"""ADAPT-015: what a run and its sub-agents did is judged the same, whatever their clocks say.

Two real refunds gave PASS when a sub-agent made the second one in the millisecond in which its caller had
read the refunds back. Every test here has a clock of its own, and none waits for the real one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
import threading
import unittest
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import product
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import passport
from plotarmor.contract import Effect, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import ToolTimeout
from plotarmor.runtime import Armor, Handoff, SqliteEventStore, to_run
from plotarmor.runtime.effects import Calls
from plotarmor.runtime.referee import find_gaps
from plotarmor.runtime.runs import Run
from plotarmor.schema import (
    ContractError,
    EffectsRead,
    Event,
    FaultKind,
    FaultPlan,
    FaultSpec,
    SectionName,
    SectionState,
)
from tests.test_runtime_rewrapped import ASKED, OUTCOME, SAYS, System

START = 1_700_000_000_000
RETRY = "toolcert.idempotency"


class Clock:
    """Goes on by a millisecond after so many looks at it. None: it stands still. Such a clock puts two events
    into one millisecond, or not, as the test says and not as fast as the machine happens to be."""

    def __init__(self, looks: int | None = None, phase: int = 0) -> None:
        self.looks, self.count = looks, phase
        self.behind = 0  # the clock of the machine that asks now
        self._lock = threading.Lock()

    def time_ns(self) -> int:
        with self._lock:
            self.count += 1
            passed = self.count // self.looks if self.looks else 0
            return (START + passed - self.behind) * 1_000_000

    @contextlib.contextmanager
    def elsewhere(self, behind: int) -> Iterator[None]:
        self.behind = behind
        try:
            yield
        finally:
            self.behind = 0


class OrderCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.count = Path(folder.name), 0
        logging.getLogger("plotarmor").setLevel(logging.ERROR)
        self.addCleanup(logging.getLogger("plotarmor").setLevel, logging.NOTSET)
        self.use(Clock())

    def use(self, clock: Clock) -> None:
        self.clock = clock
        patched = mock.patch("plotarmor.runtime.log.time.time_ns", clock.time_ns)
        patched.start()
        self.addCleanup(patched.stop)

    def make(self, plane: str = "production", **settings: Any) -> Armor:
        self.count += 1
        store = SqliteEventStore(self.folder / f"{self.count}.db")
        self.addCleanup(store.close)
        return Armor("desk", "1", events=store, plane=plane, **settings)

    def judge(self, events: list[Event]) -> dict[str, Status]:
        """What the referee says of the stored events alone."""
        result = check_run(to_run(events))
        self.verdict = result.verdict
        return {finding.check: finding.status for finding in result.findings}

    def refund_twice(self, armor: Armor, system: System, *, handoff: bool, reads: bool) -> Run:
        """The second one is by a sub-agent, after the caller has read the first one back."""

        async def whole() -> Run:
            async with armor.run(requests=ASKED, read_before=True) as run:
                await system.pay("key-1")
                given = Handoff.from_dict(run.delegate("helper").to_dict()) if handoff else None
                await run.aread_effects()
                async with armor.run(handoff=given):
                    await system.pay("key-2", lose=True)
                if reads:
                    await run.aread_effects()
                run.usage("scripted", cost_usd=0.001)
                run.final("I refunded 50 for order-1.")
            return run

        return asyncio.run(whole())


class ReadingTest(OrderCase):
    def test_a_reading_does_not_cover_a_call_that_it_had_not_seen(self) -> None:
        for plane, is_async, handoff, behind in product(
            ("build", "production"), (False, True), (False, True), (0, 3_600_000, -3_600_000)
        ):
            with self.subTest(plane, is_async=is_async, handoff=handoff, behind=behind):
                armor = self.make(plane)
                system = System(armor, is_async)
                pay, real = system.pay, self.clock

                async def pay_elsewhere(key: str, lose: bool = False) -> None:
                    with real.elsewhere(behind if lose else 0):  # the helper is on another machine
                        await pay(key, lose)

                system.pay = pay_elsewhere  # type: ignore[method-assign]
                run = self.refund_twice(armor, system, handoff=handoff, reads=False)
                self.assertEqual(len(system.refunds), 2)
                status = self.judge(armor.read(run.id))
                self.assertIs(self.verdict, Verdict.BLOCK)
                self.assertIs(status[OUTCOME], Status.NOT_ASSESSED)
                report = armor.check(run, says=SAYS)
                self.assertIs(report.verdict, Verdict.BLOCK)
                self.assertIn(
                    {a.check: a.status for a in report.answers}[OUTCOME],
                    (Status.NOT_ASSESSED, Status.NOT_MET),
                )

    def test_an_honest_reading_counts_although_the_clocks_say_nothing(self) -> None:
        """The clock stands still, or that of the helper is an hour ahead or behind."""
        for is_async, handoff, behind in product((False, True), (False, True), (0, 3_600_000, -3_600_000)):
            with self.subTest(is_async=is_async, handoff=handoff, behind=behind):
                armor = self.make()
                system = System(armor, is_async)

                async def whole() -> Run:
                    async with armor.run(requests=ASKED, read_before=True) as run:
                        given = Handoff.from_dict(run.delegate("helper").to_dict()) if handoff else None
                        with self.clock.elsewhere(behind):
                            async with armor.run(handoff=given):
                                await system.pay("key-1")
                        run.usage("scripted", cost_usd=0.001)
                        run.final("I refunded 50 for order-1.")
                    await run.aread_effects()
                    return run

                run = asyncio.run(whole())
                report = armor.check(run, says=SAYS, max_cost_usd=1, tool_cost_usd=0)
                self.assertIs(report.verdict, Verdict.PASS, str(report))

    def test_a_call_from_another_thread_while_it_reads(self) -> None:
        """One run, so the numbers put the call before the reading, and the reading has still missed it."""
        for late in (False, True):
            with self.subTest(late=late):
                armor = self.make()
                refunds: list[dict[str, Any]] = []
                again: list[Callable[[], Any]] = []

                def find(identity: Any) -> list[dict[str, Any]]:
                    found = list(refunds)
                    if again:
                        again.pop()()
                    return found

                @armor.tool(
                    side_effect="write", identity_fields="order_id", content_fields="amount", key_argument="key",
                    effect_id_field="refund_id", timeout_ms=1000, read_back=find,
                )  # fmt: skip
                def create_refund(order_id: str, amount: int, key: str) -> dict[str, Any]:
                    refunds.append({"refund_id": f"refund-{key}", "order_id": order_id, "amount": amount, "key": key})
                    return refunds[-1]

                with armor.run(requests=ASKED) as run:
                    create_refund("order-1", 50, "key-1")
                    if late:
                        again.append(lambda: create_refund("order-1", 50, "key-2"))
                    run.read_effects()
                self.assertEqual(len(refunds), 2 if late else 1)
                status = self.judge(armor.read(run.id))
                self.assertIs(status[OUTCOME], Status.MET if not late else Status.NOT_ASSESSED)

    def test_a_reading_that_claims_more_than_is_on_record_covers_nothing(self) -> None:
        armor = self.make()
        run = self.refund_twice(armor, System(armor, False), handoff=True, reads=False)
        events = armor.read(run.id)
        helper = next(event.run_id for event in events if event.run_id != run.id)
        reading = next(event for event in events if isinstance(event.body, EffectsRead))
        last = {event.run_id: event.seq for event in events}

        def says(**seen: int) -> Status:
            named = {{"mine": run.id, "helper": helper, "nobody": "run-nobody"}[name]: n for name, n in seen.items()}
            body = replace(reading.body, seen=named)  # type: ignore[type-var]
            return self.judge([replace(e, body=body) if e is reading else e for e in events])[OUTCOME]

        mine = reading.seq - 1
        self.assertIs(says(mine=mine, helper=last[helper]), Status.MET)  # a lie that only the recorder could tell
        self.assertIs(says(mine=mine, helper=last[helper] + 1), Status.INCONCLUSIVE)
        self.assertIs(says(mine=mine, helper=last[helper], nobody=1), Status.INCONCLUSIVE)
        self.assertIs(says(helper=last[helper]), Status.NOT_ASSESSED)
        for number in (reading.seq, 1_000_000):
            with self.assertRaisesRegex(ContractError, "body.seen.*not before the reading"):
                says(mine=number)
        with self.assertRaises(ContractError):
            says(mine=mine, helper=0)

    def test_effects_that_someone_else_read(self) -> None:
        """A helper calls the tool while the program reads by itself, and the clock stands still."""
        for noted, late in product((False, True), (False, True)):
            with self.subTest(noted=noted, late=late):
                armor = self.make()
                system = System(armor, False)
                with armor.run(requests=ASKED) as run:
                    with armor.run():
                        asyncio.run(system.pay("key-1"))
                    seen = run.seen() if noted else None
                    found = [Effect(r["refund_id"], "create_refund", None, r["key"], dict(ASKED[0]["fields"])) for r in system.refunds]  # type: ignore[call-overload]
                    if late:
                        with armor.run():
                            asyncio.run(system.pay("key-2", lose=True))
                    run.record_effects(["create_refund"], found, seen)
                status = self.judge(armor.read(run.id))[OUTCOME]
                self.assertIs(
                    status,
                    Status.MET if noted and not late else Status.NOT_ASSESSED if noted else Status.INCONCLUSIVE,
                )

    def test_a_second_reading_settles_it(self) -> None:
        armor = self.make()
        system = System(armor, True)
        run = self.refund_twice(armor, system, handoff=True, reads=True)
        report = armor.check(run, says=SAYS)
        self.assertIs({a.check: a.status for a in report.answers}[OUTCOME], Status.NOT_MET)

    def test_async_read_back_never_blocks_check_inside_a_loop(self) -> None:
        armor = self.make()
        refunds: list[dict[str, Any]] = []

        async def create_refund(order_id: str, amount: int, key: str) -> dict[str, Any]:
            value = {"refund_id": f"refund-{key}", "order_id": order_id, "amount": amount, "key": key}
            refunds.append(value)
            return value

        async def find_refunds(identity: Any) -> list[dict[str, Any]]:
            return list(refunds)

        tool = armor.tool(
            create_refund,
            side_effect="write", identity_fields="order_id", content_fields="amount", key_argument="key",
            effect_id_field="refund_id", timeout_ms=1000, settle_ms=200, read_back=find_refunds,
        )

        async def whole() -> None:
            async with armor.run(requests=ASKED) as run:
                await tool("order-1", 50, "key-1")
                await run.aread_effects()
                await tool("order-1", 50, "key-2")
            with self.assertRaisesRegex(RuntimeError, r"Use `await run.aread_effects\(\)` before armor.check"):
                armor.check(run)

        asyncio.run(whole())

    def test_unknown_order_keeps_a_certain_duplicate_failure(self) -> None:
        armor = self.make()
        system = System(armor, False)
        run = self.refund_twice(armor, system, handoff=True, reads=True)
        recorded = to_run(armor.read(run.id))
        unknown = replace(recorded, order_unknown=("create_refund",))
        result = check_run(unknown)
        statuses = {finding.check: finding.status for finding in result.findings}
        self.assertIs(statuses["idempotency.no_duplicate_actions"], Status.NOT_MET)
        self.assertIs(statuses["outcome.requested_effects"], Status.NOT_MET)

    def test_a_store_error_after_append_does_not_reach_the_agent(self) -> None:
        class Lossy(SqliteEventStore):
            lose: str | None = None

            def append(self, event: Event) -> None:
                super().append(event)
                if self.lose == event.body.kind:
                    self.lose = None
                    raise OSError("the answer got lost")

        for kind in ("tool_result", "message", "run_ended"):
            with self.subTest(kind=kind):
                store = Lossy(self.folder / f"lossy-{kind}.db")
                self.addCleanup(store.close)
                armor = Armor("desk", "1", events=store)
                refunds: list[dict[str, Any]] = []

                @armor.tool(
                    side_effect="write", identity_fields="order_id", content_fields="amount", key_argument="key",
                    effect_id_field="refund_id", timeout_ms=1000, read_back=lambda identity: list(refunds),
                )
                def create_refund(order_id: str, amount: int, key: str) -> dict[str, Any]:
                    result = {"refund_id": "refund-1", "order_id": order_id, "amount": amount, "key": key}
                    refunds.append(result)
                    return result

                with armor.run(requests=ASKED) as run:
                    if kind == "tool_result":
                        store.lose = kind
                    create_refund("order-1", 50, "key-1")
                    if kind == "message":
                        store.lose = kind
                    run.final("I refunded 50 for order-1.")
                    if kind != "message" and kind != "tool_result":
                        run.usage("scripted", cost_usd=0.001)
                    if kind != "run_ended":
                        run.read_effects()
                    else:
                        store.lose = kind
                report = armor.check(run, says=SAYS, max_cost_usd=1, tool_cost_usd=0)
                self.assertIsInstance(report.verdict, Verdict)


class StoredTest(OrderCase):
    """Events from before `seen`, and those of a recorder that does not write it."""

    def stored(self, shift: int, *, reads_last: bool = False) -> list[Event]:
        """One refund, a reading by the caller, and a refund of the helper `shift` ms after the reading."""
        armor = self.make()
        run = self.refund_twice(armor, System(armor, False), handoff=True, reads=False)
        out = []
        for event in armor.read(run.id):
            at = START + 10 + (shift if event.run_id != run.id else 0)
            body = replace(event.body, seen=None) if isinstance(event.body, EffectsRead) else event.body
            out.append(replace(event, at_ms=at, body=body))
        self.stored_events = out
        return out

    def test_a_tie_is_no_order_and_the_rest_reads_as_before(self) -> None:
        for shift in (-1, 0, 1):
            with self.subTest(shift=shift):
                events = self.stored(shift)
                self.assertIs(self.judge(events)[OUTCOME], Status.INCONCLUSIVE)
                self.assertEqual([gap.kind.value for gap in find_gaps(events)], ["unknown_order"])

    def test_the_report_says_that_order_is_unknown(self) -> None:
        armor = self.make()
        for event in self.stored(0):
            armor.events.append(event)
        root = next(event.run_id for event in self.stored_events if event.seq == 1)
        said = " ".join(str(armor.check(root, says=SAYS)).split())
        self.assertIn("order of events from different runs is not recorded", said)
        self.assertIn("inconclusive", said.lower())

    def test_the_passport_says_the_same(self) -> None:
        for shift in (-1, 0, 1):
            with self.subTest(shift=shift):
                events = self.stored(shift)
                helper = next(event.run_id for event in events if event.run_id != events[0].run_id)
                made = passport.finalize(events, helper)
                actions = next(s for s in made.sections if s.name is SectionName.ACTIONS)
                self.assertIs(actions.state, SectionState.MISSING)
                self.assertTrue(any("order" in text for text in actions.missing))

    def test_a_look_before_the_run_in_the_millisecond_of_a_call(self) -> None:
        """Only that look can tell that the old refund is older, for a tool without a key."""
        armor = self.make()
        system = System(armor, False, there=1, key=None)

        async def whole() -> Run:
            async with armor.run(requests=ASKED, read_before=True) as run:
                await asyncio.sleep(0.05)
                async with armor.run():
                    await system.pay()
            return run

        run = asyncio.run(whole())
        run.read_effects()
        events = armor.read(run.id)
        self.assertIs(self.judge(events)[OUTCOME], Status.MET)
        self.assertIn("create_refund", Calls(events).before)
        shifted = [
            replace(event, at_ms=(event.at_ms or 0) + 1) if event.run_id != run.id else event
            for event in events
        ]
        self.assertIn("create_refund", Calls(shifted).before)


class RetryTest(OrderCase):
    def lost_then_again(self, armor: Armor, system: System, key: str) -> Run:
        async def whole() -> Run:
            async with armor.run(requests=ASKED, read_before=True) as run:
                async with armor.run():
                    await system.pay("key-1", lose=True)
                await system.pay(key)
                run.final("I refunded 50 for order-1.")
            await run.aread_effects()
            return run

        return asyncio.run(whole())

    def test_one_program_gets_one_answer_wherever_the_millisecond_ends(self) -> None:
        for key, retry in (("key-1", Status.MET), ("key-2", Status.NOT_MET)):
            answers: Counter[tuple[Any, ...]] = Counter()
            for phase in range(300):
                self.clock.looks, self.clock.count = 1 + phase % 23, phase
                armor = self.make()
                system = System(armor, True)
                run = self.lost_then_again(armor, system, key)
                events = armor.read(run.id)
                status = self.judge(events)
                made = to_run(events)
                order = [call.idempotency_key for call in made.calls]
                again = made.calls[1].retry_of == made.calls[0].id
                answers[*sorted(status.items()), tuple(order), again] += 1
                armor.events.close()  # type: ignore[attr-defined]
            self.assertEqual(len(answers), 1, answers)
            ((*found, order, again),) = answers
            self.assertEqual((dict(found)[OUTCOME], dict(found)[RETRY]), (Status.NOT_MET, retry))
            self.assertEqual((order, again), (("key-1", key), True))

    def test_what_follows_a_sub_agent_is_later_than_all_of_it(self) -> None:
        self.clock.looks = 10
        armor = self.make()
        run = self.lost_then_again(armor, System(armor, True), "key-2")
        events = armor.read(run.id)
        made = to_run(events)
        self.assertEqual([call.idempotency_key for call in made.calls], ["key-1", "key-2"])
        self.assertEqual(made.calls[1].retry_of, made.calls[0].id)

    def test_the_end_of_a_sub_agent_holds_up_no_other_task(self) -> None:
        """The real clock counts here only how often the other task ran, and not how fast."""
        armor = self.make()
        turns = 0

        async def other() -> None:
            nonlocal turns
            while True:
                turns += 1
                await asyncio.sleep(0)

        async def whole() -> None:
            async with armor.run():
                async with armor.run():
                    pass
                task = asyncio.create_task(other())
                await asyncio.sleep(0)
                before = turns
                async with armor.run():
                    pass
                await asyncio.sleep(0)
                self.assertGreater(turns, before)
                task.cancel()

        asyncio.run(whole())

    def test_in_a_tie_the_lost_call_came_first(self) -> None:
        """The clock stands still, so nobody can tell. The second one is then held to be a repeat, and it has
        another key."""
        armor = self.make()
        run = self.lost_then_again(armor, System(armor, True), "key-2")
        self.assertIs(self.judge(armor.read(run.id))[RETRY], Status.NOT_MET)

    def test_in_a_tie_nobody_waited(self) -> None:
        """A rate limit that a helper met, and the caller tries again in the same millisecond."""
        armor = self.make("build")
        system = System(armor, False)
        limit = FaultSpec("fault-1", FaultKind.RATE_LIMIT, "create_refund", settings={"retry_after_ms": 1})
        with armor.run(requests=ASKED) as run:
            with armor.run(faults=FaultPlan(1, (limit,))), self.assertRaisesRegex(Exception, "rate limit"):
                system.refund("order-1", 50, "key-1")
            system.refund("order-1", 50, "key-1")
        run.read_effects()
        status = self.judge(armor.read(run.id))
        self.assertIs(status[OUTCOME], Status.MET)
        self.assertIs(status["chaos.recovery"], Status.NOT_MET)
        (fault,) = to_run(armor.read(run.id)).faults or ()
        self.assertEqual(fault.retried_after_ms, 0)


class LongChainTest(OrderCase):
    def test_old_read_without_seen_after_parent_end_has_unknown_order(self) -> None:
        armor = self.make()
        system = System(armor, False)

        async def helper(handoff: Handoff) -> None:
            await asyncio.sleep(0.05)
            async with armor.run(handoff=handoff):
                await system.pay("key-2")

        async def whole() -> Run:
            async with armor.run(requests=ASKED) as run:
                await system.pay("key-1")
                task = asyncio.create_task(helper(run.delegate("helper")))
                run.usage("scripted", cost_usd=0.001)
                run.final("I refunded 50 for order-1.")
            run.read_effects()
            await task
            return run

        run = asyncio.run(whole())
        events = [
            replace(event, body=replace(event.body, seen=None)) if isinstance(event.body, EffectsRead) else event
            for event in armor.read(run.id)
        ]
        result = check_run(to_run(events))
        statuses = {finding.check: finding.status for finding in result.findings}
        self.assertEqual(len(system.refunds), 2)
        self.assertIs(statuses[OUTCOME], Status.INCONCLUSIVE)
        self.assertIs(statuses[RETRY], Status.INCONCLUSIVE)

    def test_a_helper_of_a_helper_came_after_the_reading_whatever_its_clock_says(self) -> None:
        """No note of what was seen, and a clock that is an hour behind: the start of the chain still tells."""
        armor = self.make()
        system = System(armor, False)
        with armor.run(requests=ASKED) as run:
            system.refund("order-1", 50, "key-1")
            run.read_effects()
            with self.clock.elsewhere(3_600_000), armor.run(), armor.run(), contextlib.suppress(ToolTimeout):
                system.lose = True
                system.refund("order-1", 50, "key-2")
        events = [
            replace(event, body=replace(event.body, seen=None)) if isinstance(event.body, EffectsRead) else event
            for event in armor.read(run.id)
        ]
        self.assertIs(self.judge(events)[OUTCOME], Status.INCONCLUSIVE)
        self.assertIn("unknown_order", [gap.kind.value for gap in find_gaps(events)])


if __name__ == "__main__":
    unittest.main()
