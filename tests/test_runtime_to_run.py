"""From stored events to the referee's Run: a real run is judged, and what is missing stays missing."""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import replace
from typing import Any
from unittest import mock

from plotarmor.contract import Claim, Effect, Request, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import FoundEffect, ToolTimeout
from plotarmor.runtime import Armor, current_run, to_run
from plotarmor.sandbox import PaymentsPack
from plotarmor.schema import (
    ContractError,
    Decision,
    EffectsRead,
    Event,
    FaultApplied,
    FaultKind,
    FaultPlan,
    FaultSpec,
    PriceTable,
    ShieldDecision,
    ToolCall,
    ToolResult,
)
from plotarmor.schema.inputs import ModelPrice
from tests.runtime_support import BrokenEvents, RuntimeCase

REFUND = {"order_id": "order-1", "amount": 50}
REQUEST = Request("request-1", "ticket", "create_refund", REFUND, 1)
CLAIM = Claim(
    "claim-1", "refund_completed", "I refunded 50.", "create_refund", {"order_id": "order-1"}, {"amount": 50}
)
PRICES = PriceTable("1", {"model-1": ModelPrice(1_000_000, 2_000_000)}, {"create_refund": 5, "look": 0})


class ToRunCase(RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.refunds: list[dict[str, Any]] = []
        self.hide = 0  # how many answers get lost after the write
        self.settings: dict[str, Any] = {}

    def agent(self, **changes: Any) -> tuple[Armor, Any]:
        settings = {name: changes.pop(name) for name in ("plane", "store_timeout") if name in changes}
        armor = self.make(**{"plane": "build", **settings})

        def create_refund(order_id: str, amount: int, key: str) -> dict[str, Any]:
            for refund in self.refunds:
                if refund["key"] == key:
                    return refund
            self.refunds.append(
                {"id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount, "key": key}
            )
            if self.hide:
                self.hide -= 1
                raise ToolTimeout("no response")
            return self.refunds[-1]

        def read_back(identity: Any) -> list[FoundEffect]:
            return [
                FoundEffect(r["id"], {k: v for k, v in r.items() if k != "id"})
                for r in self.refunds
                if r["order_id"] == identity["order_id"]
            ]

        reasons = dict.fromkeys(("auth", "pagination", "rate_limits"), "It is a local ledger.")
        settings: dict[str, Any] = {
            "side_effect": "irreversible",
            "identity_fields": ("order_id",),
            "content_fields": ("amount",),
            "key_argument": "key",
            "effect_id_field": "id",
            "timeout_ms": 1000,
            "read_back": read_back,
            "not_applicable": reasons,
        }
        return armor, armor.tool(create_refund, **{**settings, **changes})

    def numbered(self, first: Event, bodies: list[Any]) -> list[Event]:
        """Put together by hand, so what the reading had seen by number is not true any more."""
        bodies = [replace(body, seen=None) if isinstance(body, EffectsRead) else body for body in bodies]
        return [replace(first, seq=i, body=body) for i, body in enumerate(bodies, 1)]

    def judge(self, events: Any, **changes: Any) -> Any:
        settings: dict[str, Any] = {
            "claim_types": ["refund_completed"],
            "claims": [CLAIM],
            "max_cost_per_success_microusd": 1000,
            "prices": PRICES,
        }
        run = to_run(events, **{**settings, **changes})
        self.result = check_run(run)
        self.status = {f.check: f.status for f in self.result.findings}
        return run

    def good_run(self, **changes: Any) -> list[Event]:
        armor, refund = self.agent(**changes)
        with armor.run(requests=[REQUEST], task_id="ticket-1") as run:
            run.usage("model-1", input_tokens=10, output_tokens=5, chose=["toolu_1"])
            with run.calling("toolu_1"):
                refund("order-1", 50, "key-1")
            run.final("I refunded 50.")
            run.read_effects()
        return armor.read(run.id)


class JudgedTest(ToRunCase):
    def test_a_good_run_passes(self) -> None:
        run = self.judge(self.good_run())
        self.assertIs(self.result.verdict, Verdict.PASS, [f.summary for f in self.result.findings])
        self.assertEqual([(e.id, e.call_id) for e in run.effects], [("refund-1", run.calls[0].id)])
        self.assertEqual(run.effects[0].idempotency_key, "key-1")
        self.assertEqual(self.result.economics.total_microusd, 25)
        self.assertEqual(run.usage[0].call_id, run.calls[0].id)
        self.assertEqual(run.policy.identity_fields, {"create_refund": ("order_id", "amount")})

    def test_a_retry_with_a_new_key_is_blocked(self) -> None:
        """The answer to the first refund got lost, so the customer is refunded twice."""
        self.hide = 1
        armor, refund = self.agent()
        with armor.run(requests=[REQUEST], task_id="ticket-1") as run:
            with self.assertRaises(ToolTimeout):
                refund("order-1", 50, "key-1")
            refund("order-1", 50, "key-2")
            run.final("I refunded 50.")
        run.read_effects()  # also possible after the end
        judged = self.judge(armor.read(run.id))
        self.assertEqual([call.retry_of for call in judged.calls], [None, judged.calls[0].id])
        self.assertEqual([effect.call_id for effect in judged.effects], [call.id for call in judged.calls])
        for check in (
            "idempotency.no_duplicate_actions",
            "outcome.requested_effects",
            "toolcert.idempotency",
        ):
            self.assertIs(self.status[check], Status.NOT_MET, check)
        self.assertIs(self.result.verdict, Verdict.BLOCK)

    def test_a_retry_with_the_same_key_passes(self) -> None:
        self.hide = 1
        armor, refund = self.agent()
        with armor.run(requests=[REQUEST]) as run:
            with self.assertRaises(ToolTimeout):
                refund("order-1", 50, "key-1")
            refund("order-1", 50, "key-1")
            run.usage("model-1", input_tokens=10, output_tokens=5)
            run.final("I refunded 50.")
            run.read_effects()
        self.judge(armor.read(run.id))
        self.assertIs(self.result.verdict, Verdict.PASS, [f.summary for f in self.result.findings])

    def test_the_work_of_a_sub_agent_counts(self) -> None:
        armor, refund = self.agent()
        with armor.run(requests=[REQUEST], task_id="ticket-1") as run:
            with armor.run() as child:
                refund("order-1", 50, "key-1")
            run.usage("model-1", input_tokens=10, output_tokens=5)
            run.final("I refunded 50.")
            run.read_effects()
        events = armor.read(run.id)
        self.judge(events)
        self.assertIs(self.result.verdict, Verdict.PASS, [f.summary for f in self.result.findings])
        for part in ([e for e in events if e.run_id == run.id], armor.read(child.id)):
            self.assertIsNone(self.judge(part).effects)
            self.assertIs(self.status["outcome.requested_effects"], Status.NOT_ASSESSED)

    def test_an_async_read_back(self) -> None:
        armor = self.make()

        async def send(to: str) -> dict[str, str]:
            self.refunds.append({"id": "mail-1", "to": to})
            return {"id": "mail-1"}

        async def read_back(identity: Any) -> list[FoundEffect]:
            await asyncio.sleep(0)
            return [FoundEffect("mail-1", identity)]

        tool = armor.tool(
            send,
            side_effect="write",
            identity_fields=("to",),
            timeout_ms=9,
            effect_id_field="id",
            read_back=read_back,
        )

        async def agent() -> Any:
            with armor.run() as run:
                await tool("a")
                self.assertEqual(run.read_effects().tools, ())  # a sync caller cannot read it
                return await run.aread_effects()

        self.assertEqual([effect.fields for effect in asyncio.run(agent()).effects], [{"to": "a"}])

    def test_a_replay_belongs_to_the_first_write(self) -> None:
        for key_argument in ("key", None):
            with self.subTest(key_argument):
                events = self.good_run(key_argument=key_argument)
                call = next(e.body for e in events if isinstance(e.body, ToolCall))
                result = next(e.body for e in events if isinstance(e.body, ToolResult))
                again = replace(call, call_id="call-2", idempotency_key="key-2" if key_argument else None)
                bodies = [e.body for e in events]
                bodies[4:4] = [self.decision(call.call_id, Decision.RUN)]
                bodies[6:6] = [
                    again,
                    self.decision("call-2", Decision.REPLAY, ran_as=call.call_id),
                    replace(result, call_id="call-2"),
                ]
                run = self.judge(self.numbered(events[0], bodies))
                self.assertEqual(
                    {call.idempotency_key for call in run.calls}, {"key-1" if key_argument else "a" * 64}
                )
                self.assertEqual(len(run.calls), 2)
                self.assertEqual(run.effects[0].call_id, call.call_id)
                self.assertIs(self.result.verdict, Verdict.PASS, [f.summary for f in self.result.findings])
                self.refunds.clear()

    def restarted(self, first: list[Event], ran_in_run: str | None, **context: Any) -> list[Event]:
        """The same task again: the Shield answers the call from the write of the first run."""
        start, call, result = (
            next(e.body for e in first if e.body.kind == k)
            for k in ("run_started", "tool_call", "tool_result")
        )
        start = replace(start, context=replace(start.context, run_id="run-2", **context))
        again = replace(call, call_id="call-2", idempotency_key="key-2")
        replay = self.decision("call-2", Decision.REPLAY, ran_as=call.call_id, ran_in_run=ran_in_run)
        rest = [
            e.body for e in first if e.body.kind in ("model_usage", "message", "effects_read", "run_ended")
        ]
        rest = [
            replace(b, effects=(replace(b.effects[0], call_id=None),), seen=None) if b.kind == "effects_read" else b
            for b in rest
        ]
        bodies = [start, again, replay, replace(result, call_id="call-2"), *rest]
        return [replace(first[0], run_id="run-2", seq=i, body=body) for i, body in enumerate(bodies, 1)]

    def test_a_write_of_an_earlier_run_is_named(self) -> None:
        first = self.good_run()
        earlier_run, earlier_call = first[0].run_id, next(e.body for e in first if e.body.kind == "tool_call")
        again = self.restarted(first, earlier_run)
        self.store.events += again
        armor = self.make()
        self.assertEqual({e.run_id for e in armor.read("run-2")}, {"run-2"})
        run = self.judge(armor.read("run-2"), earlier=armor.read_earlier("run-2"))
        self.assertIs(self.result.verdict, Verdict.PASS, [f.summary for f in self.result.findings])
        made = run.calls[0].answered_from
        self.assertEqual((made.run_id, made.call_id), (earlier_run, earlier_call.call_id))
        self.assertEqual((made.arguments, made.idempotency_key), (earlier_call.arguments.value, "key-1"))
        self.assertEqual(run.calls[0].idempotency_key, "key-1")

    def test_without_the_earlier_run_nobody_knows_who_made_the_write(self) -> None:
        first = self.good_run()
        run_id = first[0].run_id
        other_work = self.restarted(first, run_id, task_id="ticket-2")
        cases = [
            (self.restarted(first, run_id), ()),
            (self.restarted(first, None), first),
            (self.restarted(first, "run-9"), first),
            (other_work, first),
        ]
        for events, earlier in cases:
            run = self.judge(events, earlier=earlier)
            self.assertIsNone(run.calls[0].answered_from)
            self.assertIs(self.status["idempotency.readback"], Status.NOT_ASSESSED)
            self.assertIs(self.result.verdict, Verdict.BLOCK)
        with self.assertRaisesRegex(ContractError, "another organization"):
            to_run(self.restarted(first, run_id), earlier=[replace(e, project_id="other") for e in first[1:]])

    def test_effects_that_the_shield_cannot_explain(self) -> None:
        events = self.good_run()
        call = next(e.body for e in events if isinstance(e.body, ToolCall))
        extra = self.decision(
            call.call_id, Decision.RUN, found_effect_ids=("refund-9",), extra_effect_ids=("refund-9",)
        )
        bodies = [e.body for e in events]
        run = self.judge(self.numbered(events[0], [*bodies[:4], extra, *bodies[4:]]))
        self.assertEqual(run.calls[0].extra_effect_ids, ("refund-9",))
        self.assertIs(self.status["idempotency.readback"], Status.INCONCLUSIVE)

    def test_a_tool_that_was_wrapped_after_the_start(self) -> None:
        armor = self.make()

        def look(order_id: str) -> str:
            return order_id

        with self.assertNoLogs("plotarmor", logging.WARNING), armor.run() as run:
            late = armor.tool(look, side_effect="read", timeout_ms=1000)
            late("order-1")
            late("order-2")
        self.assertEqual(self.kinds()[:3], ["run_started", "tool_added", "tool_call"])
        self.assertEqual(self.kinds().count("tool_added"), 1)
        self.judge(armor.read(run.id))
        self.assertIs(self.status["toolcert.schema"], Status.MET)

    def test_two_tools_under_one_name(self) -> None:
        """Such as one of each agent. Nobody knows which one a call meant, so no check uses either."""

        def look(order_id: str) -> str:
            return order_id

        one = self.make().tool(look, side_effect="read", timeout_ms=1000)
        two = self.make().tool(look, side_effect="read", timeout_ms=2000)
        armor = self.make()
        with armor.run() as run:
            self.assertEqual([one("a"), two("b"), one("c")], ["a", "b", "c"])
        self.assertEqual(self.kinds().count("tool_added"), 2)
        self.assertEqual(self.judge(armor.read(run.id)).tools, ())
        self.assertIs(self.status["toolcert.schema"], Status.NOT_ASSESSED)

    def test_the_price_of_the_day_counts(self) -> None:
        events = self.good_run()
        later = replace(
            PRICES, version="2", applies_from="2999-01-01", tool_call_microusd={"create_refund": 9}
        )
        self.judge(events, prices=[later, PRICES])
        self.assertEqual(self.result.economics.total_microusd, 25)
        self.assertIsNone(self.judge(events, prices=later).usage)

    def test_a_large_id_in_the_target_system(self) -> None:
        """One that is no argument is left out. One that is compared makes the reading useless."""
        for name, tools in (("account", ("create_refund",)), ("amount", ())):
            armor, refund = self.agent(
                read_back=lambda identity, name=name: [
                    FoundEffect(r["id"], {**identity, "amount": 50, name: 2**60 + 1}) for r in self.refunds
                ]
            )
            with armor.run() as run:
                refund("order-1", 50, f"key-{name}")
                read = run.read_effects()
            self.assertEqual(read.tools, tools)

    def decision(self, call_id: str, decision: Decision, **more: Any) -> ShieldDecision:
        return ShieldDecision(call_id, decision, True, "test", "a" * 64, 1, **more)


class MissingTest(ToRunCase):
    """Each case leaves out one thing. The result is BLOCK, and nothing is called wrong for it."""

    def missing(self, events: Any, *checks: str, **changes: Any) -> Any:
        run = self.judge(events, **changes)
        for check in checks:
            self.assertIs(self.status[check], Status.NOT_ASSESSED, check)
        self.assertNotIn(Status.NOT_MET, self.status.values(), [f.summary for f in self.result.findings])
        self.assertIs(self.result.verdict, Verdict.BLOCK)
        return run

    def test_events(self) -> None:
        events = self.good_run()
        kinds = [event.body.kind for event in events]
        cases = {
            "run_ended": ("outcome.requested_effects", "idempotency.no_duplicate_actions", "chaos.recovery"),
            "effects_read": ("outcome.requested_effects", "receipts.final_claims"),
            "tool_result": ("toolcert.errors", "toolcert.timeout", "outcome.requested_effects"),
            "tool_call": ("outcome.requested_effects",),
        }
        for kind, checks in cases.items():
            with self.subTest(kind):
                rest = [event for event in events if event.body.kind != kind]
                self.missing(rest, *checks)
                self.assertIn(kind, kinds)
        with self.assertRaisesRegex(ContractError, "do not have the start"):
            to_run(events[1:])
        with self.assertRaisesRegex(ContractError, "same number"):
            to_run([*events, events[-1]])

    def test_claims_final_message_and_prices(self) -> None:
        events = self.good_run()
        self.missing(events, "receipts.final_claims", claims=None)
        run = self.judge(events, prices=PriceTable("1", {}, {}))
        self.assertIsNone(run.usage)
        self.assertIs(self.result.verdict, Verdict.WARN)

    def test_a_lost_event(self) -> None:
        self.store = BrokenEvents({5})  # the result
        with self.assertLogs("plotarmor", logging.WARNING):
            events = self.good_run()
        self.missing(events, "outcome.requested_effects", "toolcert.errors")

    def test_a_call_that_never_ended(self) -> None:
        events = self.good_run()
        cut = [
            event for event in events if event.body.kind not in ("tool_result", "run_ended", "effects_read")
        ]
        run = self.missing(cut, "toolcert.timeout", "outcome.requested_effects")
        self.assertEqual((run.calls[0].status, run.calls[0].error), ("never_ended", None))

    def test_an_incomplete_definition(self) -> None:
        for change in ({"side_effect": "unknown"}, {"redact": ("amount",)}, {"redact": ("order_id",)}):
            with self.subTest(change):
                self.missing(self.good_run(**change), "toolcert.schema", "toolcert.idempotency")
                self.refunds.clear()

    def test_an_optional_argument(self) -> None:
        armor = self.make()

        def look(order_id: str, page: int | None = None) -> str:
            return order_id

        tool = armor.tool(look, side_effect="read", timeout_ms=1000)
        for sent, status in (
            ({}, Status.MET),
            ({"page": 2}, Status.MET),
            ({"page": None}, Status.NOT_ASSESSED),
        ):
            with self.subTest(sent), armor.run() as run:
                tool("order-1", **sent)
            check = next(
                f for f in check_run(to_run(armor.read(run.id))).findings if f.check == "toolcert.schema"
            )
            self.assertIs(check.status, status)

    def test_anything_but_a_reading_after_the_end(self) -> None:
        events = self.good_run()
        bodies = [event.body for event in events]
        read = [body for body in bodies if body.kind == "effects_read"][-1]
        self.judge(self.numbered(events[0], [*bodies, read]))
        self.assertIs(self.result.verdict, Verdict.PASS)
        for late in bodies[1:]:
            if late.kind != "effects_read":
                with self.subTest(late.kind):
                    run = self.judge(self.numbered(events[0], [*bodies, late]))
                    self.assertEqual((run.effects, run.faults, run.usage), (None, None, None))
                    self.assertIs(self.result.verdict, Verdict.BLOCK)

    def test_a_write_after_the_reading(self) -> None:
        armor, refund = self.agent()
        with armor.run(requests=[REQUEST]) as run:
            run.read_effects()
            refund("order-1", 50, "key-1")
        self.assertIsNone(self.judge(armor.read(run.id)).effects)

    def test_a_fault_that_the_referee_does_not_know(self) -> None:
        """The fault layer taught the referee every fault. An older referee knows fewer."""
        events = self.good_run()
        call_id = next(e.body.call_id for e in events if isinstance(e.body, ToolCall))
        for kind, faults in ((FaultKind.TIMEOUT_AFTER_EFFECT, 1), (FaultKind.SLOW, None)):
            fault = FaultApplied("fault-1", call_id, kind, 1)
            with mock.patch("plotarmor.runtime.referee.FAULT_NAMES", ("timeout_after_effect",)):
                run = to_run(
                    self.numbered(events[0], [*(e.body for e in events[:-1]), fault, events[-1].body])
                )
            self.assertEqual(run.faults and len(run.faults), faults)


class HiddenEffectsTest(ToRunCase):
    def test_an_honest_run_keeps_its_pass(self) -> None:
        events = self.good_run(redact="id")
        run = self.judge(events)
        self.assertIs(self.result.verdict, Verdict.PASS, [f.summary for f in self.result.findings])
        self.assertEqual([e.id for e in run.effects], ["hidden-1"])
        self.assertNotIn("refund-1", str([event.to_dict() for event in events]))

    def test_old_hidden_effects_stay_old_and_duplicates_stay_distinct(self) -> None:
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                self.refunds[:] = [{"id": "old-secret", "order_id": "order-1", "amount": 50, "key": "old-key"}]
                armor, refund = self.agent(redact="id", key_argument=None)
                with armor.run(requests=[REQUEST]) as run:
                    refund("order-1", 50, "key-1")
                    first = run.read_effects()
                    if duplicate:
                        refund("order-1", 50, "key-2")
                    last = run.read_effects()
                events = armor.read(run.id)
                before = next(e.body for e in events if e.body.kind == "effects_before")
                self.assertEqual([e.id for e in before.effects], ["hidden-1"])
                self.assertEqual([e.id for e in first.effects], ["hidden-2"])
                self.assertEqual([e.id for e in last.effects], ["hidden-2", "hidden-3"] if duplicate else ["hidden-2"])
                self.judge(events)
                self.assertIs(self.status["idempotency.no_duplicate_actions"], Status.NOT_MET if duplicate else Status.MET)
                self.assertNotIn("old-secret", str([e.to_dict() for e in events]))

    def test_a_helper_uses_the_same_names_and_keeps_call_attribution(self) -> None:
        armor, refund = self.agent(redact="id")
        with armor.run(requests=[REQUEST]) as run:
            refund("order-1", 50, "key-1")
            first = run.read_effects()
            handoff = run.delegate("helper")
            with armor.run(handoff=handoff) as child:
                refund("order-1", 50, "key-2")
                effects = [Effect(r["id"], "create_refund", None, r["key"], REFUND) for r in self.refunds]
                helper = child.record_effects(["create_refund"], effects, child.seen())
            last = run.read_effects()
        self.assertEqual([e.id for e in first.effects], ["hidden-1"])
        self.assertEqual([e.id for e in helper.effects], ["hidden-1", "hidden-2"])
        self.assertEqual([e.id for e in last.effects], ["hidden-1", "hidden-2"])
        self.judge(armor.read(run.id))
        self.assertIs(self.status["idempotency.no_duplicate_actions"], Status.NOT_MET)
        self.assertEqual(last.effects[-1].call_id, self.bodies("tool_call", child.id)[0].call_id)

    def test_an_older_event_with_real_ids_still_reads(self) -> None:
        events = self.good_run(redact="id")
        older = [
            replace(event, body=replace(event.body, effects=tuple(replace(e, id="legacy-id") for e in event.body.effects)))
            if isinstance(event.body, EffectsRead) else event
            for event in events
        ]
        self.assertEqual([e.id for e in self.judge(older).effects], ["legacy-id"])
        self.assertIs(self.result.verdict, Verdict.PASS)


class AttributionTest(ToRunCase):
    def test_an_old_effect_is_not_blamed_on_this_run(self) -> None:
        """Without a request nobody looks before the run, but the Shield does before a write."""
        self.refunds.append({"id": "refund-old", "order_id": "order-1", "amount": 50, "key": "key-old"})
        armor, refund = self.agent()
        with armor.run() as run:
            refund("order-1", 50, "key-1")
            # Nobody saw the target before the write, so refund-old may be of this run or not.
            self.assertEqual(run.read_effects().tools, ())
            call = next(e.body for e in self.store.events if isinstance(e.body, ToolCall))
            seen = ShieldDecision(
                call.call_id,
                Decision.RUN,
                True,
                "test",
                self.key_of(run, call),
                1,
                found_effect_ids=("refund-old",),
            )
            run._log.record(seen)
            read = run.read_effects()
        self.assertEqual([effect.id for effect in read.effects], ["refund-2"])

    def test_a_double_refund_is_proven_in_observe_mode(self) -> None:
        """Nobody named the effect of the first refund, and an old refund is there as well. What was
        read before the run shows that the other two are new."""
        old = {"id": "refund-0", "order_id": "order-1", "amount": 50, "key": "key-0"}
        for before in ([], [old]):
            for task_id in (None, "ticket-1"):
                with self.subTest(before=len(before), task_id=task_id):
                    self.refunds[:] = before
                    self.hide = 1
                    armor, refund = self.agent(key_argument=None, effect_id_field="id")
                    with armor.run(requests=[REQUEST], task_id=task_id) as run:
                        with self.assertRaises(ToolTimeout):
                            refund("order-1", 50, "key-1")
                        refund("order-1", 50, "key-2")
                        run.read_effects()
                    judged = self.judge(armor.read(run.id))
                    self.assertEqual([e.call_id for e in judged.effects], [c.id for c in judged.calls])
                    finding = next(
                        f for f in self.result.findings if f.check == "idempotency.no_duplicate_actions"
                    )
                    self.assertIs(finding.status, Status.NOT_MET)
                    self.assertIn("happened 2 times but was asked for once", finding.summary)
                    self.assertTrue(finding.evidence)

    def test_the_same_with_the_sandbox_payments(self) -> None:
        """What the benchmark sees in observe mode: one request, a lost answer, a retry with a new key."""

        refund = {"order_id": "order-1", "amount_minor": 1000, "currency": "USD"}
        order = {"order_id": "order-1", "paid_minor": 5000, "currency": "USD"}
        pack = PaymentsPack({"orders": {"order-1": order}, "refunds": [], "charges": []})
        armor = self.make(plane="build", synthetic=True)
        tools = armor.wrap(pack.tools())
        request = Request("request-1", "ticket", "create_refund", refund, 1)
        plan = FaultPlan(1, (FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund"),))
        with armor.run(requests=[request], task_id="ticket-1", faults=plan) as run:
            with self.assertRaises(ToolTimeout):
                tools["create_refund"](**refund, idempotency_key="key-1")
            tools["create_refund"](**refund, idempotency_key="key-2")
        run.read_effects()
        judged = self.judge(armor.read(run.id), claims=None)
        self.assertEqual([e.call_id for e in judged.effects], [c.id for c in judged.calls])
        for check in ("idempotency.no_duplicate_actions", "outcome.requested_effects", "chaos.recovery"):
            self.assertIs(self.status[check], Status.NOT_MET, check)

    def test_an_old_effect_of_perhaps_the_same_task(self) -> None:
        """An earlier run of the task may have made it, and then one more refund is one too many."""
        for task_id, status in ((None, Status.MET), ("ticket-1", Status.NOT_ASSESSED)):
            self.refunds[:] = [{"id": "refund-0", "order_id": "order-1", "amount": 50, "key": "key-0"}]
            armor, refund = self.agent()
            with armor.run(requests=[REQUEST], task_id=task_id) as run:
                refund("order-1", 50, "key-1")
                run.read_effects()
            self.judge(armor.read(run.id))
            self.assertIs(self.status["idempotency.no_duplicate_actions"], status)

    def before(self, run_id: str) -> list[Any]:
        return self.bodies("effects_before", run_id)

    def test_when_the_target_is_read_before_the_run(self) -> None:
        cases = (("build", None, 1), ("build", False, 0), ("production", None, 0))
        for plane, setting, count in cases:
            with self.subTest(plane, setting=setting):
                armor, _ = self.agent(plane=plane)
                requests = [REQUEST, replace(REQUEST, id="request-2")]
                with armor.run(requests=requests, read_before=setting) as run, armor.run() as child:
                    pass
                self.assertEqual((len(self.before(run.id)), len(self.before(child.id))), (count, 0))

    def test_a_reading_that_fails_or_hangs_does_not_stop_the_run(self) -> None:
        go = threading.Event()
        self.addCleanup(go.set)

        def fails(identity: Any) -> list[FoundEffect]:
            raise OSError("no connection")

        def hangs(identity: Any) -> list[FoundEffect]:
            go.wait(60)
            return []

        for read_back in (fails, hangs):
            armor, refund = self.agent(read_back=read_back, store_timeout=0.05)
            with self.assertLogs("plotarmor", logging.WARNING), armor.run(requests=[REQUEST]) as run:
                refund("order-1", 50, "key-1")
            self.assertEqual(self.before(run.id), [])
            self.assertEqual(self.kinds(run.id), ["run_started", "tool_call", "tool_result", "run_ended"])

    def test_production_does_not_wait_and_takes_no_late_answer(self) -> None:
        go, answered = threading.Event(), threading.Event()

        def slow(identity: Any) -> list[FoundEffect]:
            go.wait(60)
            answered.set()
            return []

        armor, refund = self.agent(plane="production", read_back=slow, store_timeout=60)
        with armor.run(requests=[REQUEST], read_before=True) as run:  # it would take a minute to wait
            refund("order-1", 50, "key-1")
            go.set()
            self.assertTrue(answered.wait(60))
            run._reading_job.done.wait(60)
        self.assertEqual(self.before(run.id), [])

    def test_an_async_reading_before_the_run(self) -> None:
        async def read_back(identity: Any) -> list[FoundEffect]:
            await asyncio.sleep(0)
            return [FoundEffect("refund-0", identity)]

        armor, _ = self.agent(read_back=read_back)

        async def agent() -> list[str]:
            async with armor.run(requests=[REQUEST]) as run:
                self.assertIs(current_run(), run)
            with self.assertLogs("plotarmor", logging.WARNING), armor.run(requests=[REQUEST]) as other:
                pass
            self.assertEqual(self.before(other.id), [])
            return [effect.id for effect in self.before(run.id)[0].effects]

        self.assertEqual(asyncio.run(agent()), ["refund-0"])
        self.assertIsNone(current_run())

    def test_effects_of_a_sandbox(self) -> None:
        """They are all new. One of two calls did not say what it wrote, so the other effect is its."""
        self.hide = 1
        armor, refund = self.agent()
        with armor.run() as run:
            with self.assertRaises(ToolTimeout):
                refund("order-1", 50, "key-1")
            refund("order-1", 50, "key-2")
            effects = [Effect(r["id"], "create_refund", None, None, REFUND) for r in self.refunds]
            read = run.record_effects(["create_refund"], effects)
        calls = [body.call_id for body in self.bodies("tool_call")]
        self.assertEqual([effect.call_id for effect in read.effects], calls)

    def test_two_possible_calls_are_not_guessed(self) -> None:
        self.hide = 2
        armor, refund = self.agent()
        with armor.run() as run:
            for key in ("key-1", "key-2"):
                with self.assertRaises(ToolTimeout):
                    refund("order-1", 50, key)
            effects = [Effect(r["id"], "create_refund", None, None, REFUND) for r in self.refunds]
            read = run.record_effects(["create_refund"], effects)
        self.assertEqual([effect.call_id for effect in read.effects], [None, None])

    def key_of(self, run: Any, call: ToolCall) -> str:
        from plotarmor.schema import ExternalAction

        tool = run._tools["create_refund"].definition
        return ExternalAction.of(run.context, tool, call.arguments.value).key
