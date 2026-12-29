from __future__ import annotations

import asyncio
import gc
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest import mock

from plotarmor.interfaces import ReadRefused, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import Decision, Request
from tests.runtime_support import RuntimeCase


class RunPolicyTest(RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.writes: list[tuple[str, int]] = []

    def tools(self, **settings: Any) -> tuple[Armor, Any, Any]:
        mode = settings.pop("mode", "guard")
        armor = self.make(mode=mode, actions=self.path.with_name("claims.db"), **settings)
        self.addCleanup(lambda: getattr(armor._actions._store, "close", lambda: None)())

        @armor.tool(side_effect="write", identity_fields="order_id", content_fields="amount", timeout_ms=1000)
        def refund(order_id: str, amount: int) -> dict[str, Any]:
            self.writes.append((order_id, amount))
            return {"order_id": order_id, "amount": amount}

        @armor.tool(side_effect="read")
        def lookup(order_id: str) -> str:
            return order_id

        return armor, refund, lookup

    def test_complete_requests_refuse_uncovered_sync_write_and_record_setting(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)
        request = Request("request-1", "customer", "refund", {"order_id": "order-1", "amount": 20}, 1)
        with armor.run(requests=[request]) as run:
            with self.assertRaises(WriteRefused) as caught:
                refund("order-1", 21)
        self.assertIn("refund (order_id='order-1', amount=20)", str(caught.exception))
        decision = self.bodies("shield_decision", run.id)[0]
        self.assertEqual(
            (decision.decision, decision.refused_by, decision.enforced),
            (Decision.REFUSE_NOT_REQUESTED, "requests", True),
        )
        self.assertEqual(self.writes, [])

    def test_missing_requests_allow_and_say_once(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)
        with self.assertLogs("plotarmor.runtime", "WARNING") as logs, armor.run() as run:
            refund("order-1", 20)
            refund("order-2", 20)
        self.assertEqual(len(logs.output), 1)
        decisions = self.bodies("shield_decision", run.id)
        self.assertEqual(len([body for body in decisions if body.decision is Decision.REQUESTS_UNKNOWN]), 1)

    def test_complete_requests_refuse_uncovered_async_write(self) -> None:
        armor = self.make(mode="guard", actions=self.path.with_name("claims-async.db"), requests_complete=True)
        self.addCleanup(lambda: getattr(armor._actions._store, "close", lambda: None)())

        async def refund(order_id: str, amount: int) -> dict[str, Any]:
            self.writes.append((order_id, amount))
            return {"order_id": order_id, "amount": amount}

        tool = armor.tool(
            refund, side_effect="write", identity_fields="order_id", content_fields="amount", timeout_ms=1000
        )
        request = Request("request-1", "customer", "refund", {"order_id": "order-1", "amount": 20}, 1)

        async def agent() -> None:
            async with armor.run(requests=[request]):
                with self.assertRaises(WriteRefused):
                    await tool("order-1", 21)

        asyncio.run(agent())
        self.assertEqual(self.writes, [])

    def test_empty_requests_refuse_sync_and_async_writes(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)

        async def later() -> dict[str, Any]:
            return refund("order-1", 20)

        with armor.run(requests=[]):
            with self.assertRaises(WriteRefused):
                refund("order-1", 20)
            with self.assertRaises(WriteRefused):
                asyncio.run(later())
        self.assertEqual(self.writes, [])

    def test_request_count_blocks_distinct_action_keys(self) -> None:
        armor = self.make(mode="guard", actions=self.path.with_name("claims-count.db"), requests_complete=True)
        self.addCleanup(lambda: getattr(armor._actions._store, "close", lambda: None)())
        sent: list[str] = []

        @armor.tool(side_effect="write", identity_fields=("to", "subject"), content_fields="body", timeout_ms=1000)
        def send(to: str, subject: str, body: str) -> dict[str, str]:
            sent.append(subject)
            return {"to": to, "subject": subject, "body": body}

        request = Request("request-1", "customer", "send", {"to": "maya"}, 1)
        with armor.run(requests=[request]):
            send("maya", "one", "body")
            with self.assertRaises(WriteRefused):
                send("maya", "two", "body")
        self.assertEqual(sent, ["one"])

    def test_specific_request_wins_over_wildcard_in_any_order(self) -> None:
        for requests in (
            (
                {"tool": "refund", "fields": {}, "count": 1},
                {"tool": "refund", "fields": {"order_id": "order-1"}, "count": 1},
                {"tool": "refund", "fields": {"order_id": "order-2"}, "count": 1},
            ),
            (
                {"tool": "refund", "fields": {"order_id": "order-1"}, "count": 1},
                {"tool": "refund", "fields": {}, "count": 1},
                {"tool": "refund", "fields": {"order_id": "order-2"}, "count": 1},
            ),
        ):
            with self.subTest(requests=requests):
                armor, refund, _ = self.tools(requests_complete=True)
                with armor.run(requests=requests):
                    refund("order-1", 20)
                    refund("order-2", 20)
                    refund("order-3", 20)
                self.assertEqual(
                    self.writes,
                    [("order-1", 20), ("order-2", 20), ("order-3", 20)],
                )
                self.writes.clear()

    def test_replay_does_not_consume_request_count(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)
        request = Request("request-1", "customer", "refund", {"order_id": "order-1", "amount": 20}, 1)
        with armor.run(requests=[request]):
            first = refund("order-1", 20)
            self.assertEqual(refund("order-1", 20), first)
        self.assertEqual(self.writes, [("order-1", 20)])

    def test_request_count_is_atomic_for_two_threads(self) -> None:
        armor = self.make(mode="guard", actions=self.path.with_name("claims-thread.db"), requests_complete=True)
        self.addCleanup(lambda: getattr(armor._actions._store, "close", lambda: None)())
        sent: list[str] = []

        @armor.tool(side_effect="write", identity_fields=("to", "subject"), content_fields="body", timeout_ms=1000)
        def send(to: str, subject: str, body: str) -> dict[str, str]:
            sent.append(subject)
            return {"to": to, "subject": subject, "body": body}

        request = Request("request-1", "customer", "send", {"to": "maya"}, 1)
        with armor.run(requests=[request]) as run:
            bound = run.bind(send)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda subject: _call_policy(bound, subject), ("one", "two")))
        self.assertEqual(sorted(results), ["ok", "refused"])
        self.assertEqual(len(sent), 1)

    def test_run_guard_failure_uses_shield_failure_policy(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)
        request = Request("request-1", "customer", "refund", {"order_id": "order-1"}, 1)
        with mock.patch("plotarmor.runtime.layers.matching_requests", side_effect=RuntimeError("bad comparison")):
            with armor.run(requests=[request]) as run:
                with self.assertRaises(WriteRefused) as caught:
                    refund("order-1", 20)
        self.assertEqual(caught.exception.code, Decision.SHIELD_FAILED.value)
        decision = self.bodies("shield_decision", run.id)[0]
        self.assertEqual((decision.decision, decision.enforced), (Decision.SHIELD_FAILED, True))
        self.assertEqual(self.writes, [])

    def test_unknown_cost_refusal_gives_owner_action(self) -> None:
        armor, _, lookup = self.tools(max_cost_usd=0.01)
        with self.assertRaises(ReadRefused) as caught:
            with armor.run(max_cost_usd=0.01) as active:
                active.usage("model")
                lookup("order-1")
        self.assertIn("Give PlotArmor the cost", str(caught.exception))

    def test_handoff_object_holds_policy_without_serializing_it(self) -> None:
        armor, _, _ = self.tools(max_calls=1)
        with armor.run() as root:
            handoff = root.delegate("helper")
        data = handoff.to_dict()
        self.assertNotIn("_policy", data)
        self.assertEqual(handoff.to_dict(), data)

    def test_dropped_handoffs_release_policies(self) -> None:
        from plotarmor.runtime.runs import _policies

        gc.collect()
        before = len(_policies)  # runs of other tests may still be alive
        armor = self.make(mode="guard", actions=self.path.with_name("claims-many.db"))
        handoffs = []
        for _ in range(100):
            with armor.run() as root:
                handoffs.append(root.delegate("helper"))
        del handoffs, root, armor
        gc.collect()
        self.assertLessEqual(len(_policies), before)

    def test_used_handoff_keeps_policy_after_root_collection(self) -> None:
        armor, _, lookup = self.tools(max_calls=1)
        root = armor.run()
        root.start()
        lookup("one")
        handoff = root.delegate("helper")
        root.end()
        del root
        gc.collect()
        with armor.run(handoff=handoff):
            with self.assertRaises(ReadRefused) as caught:
                lookup("two")
        self.assertEqual(caught.exception.code, Decision.REFUSE_LIMIT.value)

    def test_subagent_refusal_is_recorded_in_child_run(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)
        with armor.run(requests=[{"tool": "refund", "fields": {}, "count": 1}]) as root:
            refund("order-1", 20)
            handoff = root.delegate("helper")
            with armor.run(handoff=handoff) as child:
                with self.assertRaises(WriteRefused):
                    refund("order-2", 20)
        self.assertEqual(
            [body.decision for body in self.bodies("shield_decision", root.id)],
            [Decision.RUN],
        )
        self.assertEqual(
            [body.decision for body in self.bodies("shield_decision", child.id)],
            [Decision.REFUSE_NOT_REQUESTED],
        )

    def test_subagent_shares_request_count(self) -> None:
        armor, refund, _ = self.tools(requests_complete=True)
        with armor.run(requests=[{"tool": "refund", "fields": {}, "count": 1}]) as root:
            refund("order-1", 20)
            handoff = root.delegate("helper")
            with armor.run(handoff=handoff):
                with self.assertRaises(WriteRefused) as caught:
                    refund("order-2", 20)
        self.assertEqual(caught.exception.code, Decision.REFUSE_NOT_REQUESTED.value)
        self.assertEqual(self.writes, [("order-1", 20)])

    def test_subagent_shares_all_run_limits(self) -> None:
        armor, _, lookup = self.tools(max_calls=1, max_seconds=0.01, max_cost_usd=0.01)
        with armor.run() as root:
            root.usage("model", cost_usd=0.02)
            time.sleep(0.02)
            handoff = root.delegate("helper")
            with armor.run(handoff=handoff):
                with self.assertRaises(ReadRefused) as caught:
                    lookup("order-2")
        self.assertEqual(caught.exception.code, Decision.REFUSE_LIMIT.value)

    def test_refuse_tool_shows_allowed_tools_without_request_values(self) -> None:
        armor, _, lookup = self.tools(tools=["refund"])
        with armor.run(requests=[Request("r", "customer", "refund", {"order_id": "secret-order"}, 1)]):
            with self.assertRaises(ReadRefused) as caught:
                lookup("other-order")
        self.assertIn("this run allows refund", str(caught.exception))
        self.assertNotIn("secret-order", str(caught.exception))

    def test_request_text_uses_the_request_tool_redaction(self) -> None:
        armor = self.make(
            mode="guard", actions=self.path.with_name("claims-redact.db"), requests_complete=True, tools=[]
        )
        self.addCleanup(lambda: getattr(armor._actions._store, "close", lambda: None)())

        @armor.tool(side_effect="write", identity_fields="order_id", timeout_ms=1000, redact=("secret",))
        def refund(order_id: str, secret: str) -> str:
            return order_id

        lookup = armor.tool(lambda order_id: order_id, name="lookup", side_effect="read")
        with armor.run(requests=[Request("r", "customer", "refund", {"order_id": "o", "secret": "TOP"}, 1)]):
            with self.assertRaises(ReadRefused) as caught:
                lookup("o")
        self.assertNotIn("TOP", str(caught.exception))

    def test_invalid_usage_cost_does_not_change_the_limit_counter(self) -> None:
        armor, _, lookup = self.tools(max_cost_usd=0.01)
        with armor.run() as run:
            run.usage("model", cost_usd=0.02)
            run.usage("model", cost_usd=-1.0)
            run.usage("model", cost_microusd=-1)
            run.usage("model", cost_usd=float("nan"))
            with self.assertRaises(ReadRefused) as caught:
                lookup("order-1")
        self.assertEqual(caught.exception.code, Decision.REFUSE_LIMIT.value)

    def test_tools_reject_unhashable_names_with_value_error(self) -> None:
        for value in (1, []):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "tools must contain"):
                self.make(tools=[value])

    def test_tool_allowlist_refuses_reads_before_the_tool(self) -> None:
        armor, _, lookup = self.tools(tools=["refund"])
        with armor.run() as run:
            with self.assertRaises(ReadRefused):
                lookup("order-1")
        decision = self.bodies("shield_decision", run.id)[0]
        self.assertEqual((decision.decision, decision.refused_by), (Decision.REFUSE_TOOL, "tools"))

    def test_limits_count_reads_and_refuse_before_the_tool(self) -> None:
        armor, _, lookup = self.tools(max_calls=1)
        with armor.run() as run:
            self.assertEqual(lookup("order-1"), "order-1")
            with self.assertRaises(ReadRefused) as caught:
                lookup("order-2")
        self.assertIn("call limit 1", str(caught.exception))
        self.assertEqual(
            len([body for body in self.bodies("shield_decision", run.id) if body.refused_by == "limit"]), 1
        )

    def test_observe_records_a_limit_without_refusing(self) -> None:
        armor, _, lookup = self.tools(mode="observe", max_calls=1)
        with armor.run() as run:
            lookup("order-1")
            lookup("order-2")
        decisions = self.bodies("shield_decision", run.id)
        self.assertEqual(
            (decisions[-1].decision, decisions[-1].enforced, decisions[-1].refused_by),
            (Decision.REFUSE_LIMIT, False, "limit"),
        )

    def test_known_usage_cost_blocks_the_next_call(self) -> None:
        armor, _, lookup = self.tools(max_cost_usd=0.01)
        with armor.run() as run:
            run.usage("model", cost_usd=0.02)
            with self.assertRaises(ReadRefused):
                lookup("order-1")
        self.assertEqual(self.bodies("shield_decision", run.id)[0].refused_by, "limit")

    def test_unknown_usage_cost_does_not_count_as_zero(self) -> None:
        armor, _, lookup = self.tools(max_cost_usd=0.01)
        with armor.run() as run:
            run.usage("model")
            with self.assertRaises(ReadRefused) as caught:
                lookup("order-1")
        self.assertIn("unknown", str(caught.exception))


def _call_policy(tool: Any, subject: str) -> str:
    try:
        tool("maya", subject, "body")
    except WriteRefused:
        return "refused"
    return "ok"
