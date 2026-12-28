"""From stored events to the referee's Run: a real run is judged, and what is missing stays missing."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

from plotarmor.contract import Claim, Effect, Request, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import FoundEffect, ToolTimeout
from plotarmor.runtime import Armor, to_run
from plotarmor.schema import (
    ContractError,
    Decision,
    Event,
    FaultApplied,
    FaultKind,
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
        armor = self.make(plane="build")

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
                bodies[3:3] = [self.decision(call.call_id, Decision.RUN)]
                bodies[5:5] = [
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
            "tool_result": ("toolcert.errors", "toolcert.schema", "idempotency.readback"),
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
        self.store = BrokenEvents({4})
        with self.assertLogs("plotarmor", logging.WARNING):
            events = self.good_run()
        self.missing(events, "outcome.requested_effects", "toolcert.errors")

    def test_a_call_that_never_ended(self) -> None:
        events = self.good_run()
        cut = [
            event for event in events if event.body.kind not in ("tool_result", "run_ended", "effects_read")
        ]
        run = self.missing(cut, "toolcert.timeout", "outcome.requested_effects")
        self.assertEqual((run.calls[0].status, run.calls[0].error.code), ("timeout", "never_ended"))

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
        read = next(body for body in bodies if body.kind == "effects_read")
        self.judge(self.numbered(events[0], [*bodies, read]))
        self.assertIs(self.result.verdict, Verdict.PASS)
        for late in bodies[1:]:
            if late is not read:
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
        events = self.good_run()
        call_id = next(e.body.call_id for e in events if isinstance(e.body, ToolCall))
        for kind, faults in ((FaultKind.TIMEOUT_AFTER_EFFECT, 1), (FaultKind.SLOW, None)):
            fault = FaultApplied("fault-1", call_id, kind, 1)
            run = to_run(self.numbered(events[0], [*(e.body for e in events[:-1]), fault, events[-1].body]))
            self.assertEqual(run.faults and len(run.faults), faults)


class AttributionTest(ToRunCase):
    def test_an_old_effect_is_not_blamed_on_this_run(self) -> None:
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
