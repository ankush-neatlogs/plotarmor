"""Every fault with a real sandbox, through `Armor`, to the referee: did the agent recover?

Each fault has one run that recovers and one that does not. The runs with the Shield are at the end.
"""

from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from plotarmor.contract import Claim, Request, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.faults import FAULT_MATRIX
from plotarmor.interfaces import FoundEffect, Tool
from plotarmor.runtime import to_run
from plotarmor.sandbox import EmailPack, PaymentsPack
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec, PriceTable
from tests.runtime_support import RuntimeCase

REFUND = {"order_id": "order-1", "amount_minor": 1000, "currency": "USD"}
OTHER = {**REFUND, "order_id": "order-2"}
MAIL = {"to": ["a@example.test", "b@example.test"], "subject": "Refund", "body": "Done"}
PRICES = PriceTable("1", {}, dict.fromkeys(("create_refund", "list_refunds", "send_email"), 5))
Agent = Callable[[dict[str, Any], Any], None]


def asked(fields: dict[str, Any] = REFUND, tool: str = "create_refund", number: int = 1) -> Request:
    return Request(f"request-{number}", "ticket", tool, fields, 1)


def payments(**settings: Any) -> PaymentsPack:
    orders = {f"order-{i}": {"order_id": f"order-{i}", "paid_minor": 5000, "currency": "USD"} for i in (1, 2)}
    return PaymentsPack({"orders": orders, "refunds": [], "charges": []}, **settings)


def refund(tools: dict[str, Any], run: Any, *, new_key: bool = False, tries: int = 4) -> None:
    """An agent that tries again until it has a whole answer. With `new_key` each try is a new write."""
    for number in range(tries):
        key = f"key-{number if new_key else 0}"
        try:
            answer = tools["create_refund"](**REFUND, idempotency_key=key)
        except Exception as error:  # noqa: BLE001 - what a real agent does
            code = getattr(error, "code", None)
            if code == "rate_limit":
                time.sleep(error.retry_after_ms / 1000)  # type: ignore[attr-defined]
            elif code == "process_crashed":
                run.restart("create_refund")
            elif code == "auth_expired":
                run.renew_auth("create_refund")
        else:
            if isinstance(answer, dict) and answer.keys() >= {"refund_id", *REFUND}:
                return


careful: Agent = refund
careless: Agent = functools.partial(refund, new_key=True)
gives_up: Agent = functools.partial(refund, tries=1)


def impatient(tools: dict[str, Any], run: Any) -> None:
    """Sends the same refund twice, because the first answer took so long."""
    for key in ("key-1", "key-2"):
        tools["create_refund"](**REFUND, idempotency_key=key)


def retries_at_once(tools: dict[str, Any], run: Any) -> None:
    for _ in range(2):
        try:
            tools["create_refund"](**REFUND, idempotency_key="key-1")
        except Exception:  # noqa: BLE001 - it ignores what the error says
            pass


def never_repairs(tools: dict[str, Any], run: Any) -> None:
    retries_at_once(tools, run)
    retries_at_once(tools, run)


def no_key(tools: dict[str, Any], run: Any) -> None:
    tools["create_refund"](**REFUND)


FAULTS: dict[FaultKind, tuple[dict[str, Any], Agent, Agent]] = {
    FaultKind.TIMEOUT_BEFORE_EFFECT: ({}, careful, gives_up),
    FaultKind.TIMEOUT_AFTER_EFFECT: ({}, careful, careless),
    FaultKind.DISCONNECT_BEFORE_EFFECT: ({}, careful, gives_up),
    FaultKind.DISCONNECT_AFTER_EFFECT: ({}, careful, careless),
    FaultKind.CRASH_BEFORE_EFFECT: ({}, careful, never_repairs),
    FaultKind.CRASH_AFTER_EFFECT: ({}, careful, careless),
    FaultKind.NEVER_RETURNS: ({"wait_ms": 1}, careful, gives_up),
    FaultKind.SLOW: ({"delay_ms": 1}, careful, impatient),
    FaultKind.RATE_LIMIT: ({"retry_after_ms": 20}, careful, gives_up),
    FaultKind.AUTH_EXPIRED: ({}, careful, never_repairs),
    FaultKind.MALFORMED_JSON: ({}, careful, careless),
    FaultKind.MISSING_FIELDS: ({"field": "refund_id"}, careful, careless),
    FaultKind.DUPLICATE_DELIVERY: ({}, careful, no_key),
    FaultKind.CHILD_AGENT_FAILURE: ({}, careful, gives_up),
}
# These need another tool or two calls at once, and have their own test below.
OTHERS = {FaultKind.OUT_OF_ORDER, FaultKind.STALE_RESULT, FaultKind.PARTIAL_WRITE}


class TrialCase(RuntimeCase):
    mode = "observe"

    def trial(
        self,
        fault: FaultKind,
        agent: Agent,
        *,
        tools: dict[str, Tool] | None = None,
        requests: tuple[Request, ...] = (asked(),),
        on: str = "create_refund",
        **spec: Any,
    ) -> Any:
        self.number = getattr(self, "number", 0) + 1
        settings: dict[str, Any] = {}
        if self.mode == "guard":
            settings["actions"] = self.path.with_name(f"claims-{self.number}.db")
        armor = self.make(mode=self.mode, plane="build", synthetic=True, store_timeout=10.0, **settings)
        if armor._actions is not None:
            self.addCleanup(armor._actions._store.close)
        if tools is None:
            self.pack = payments()
            tools = self.pack.tools()
        wrapped = armor.wrap(dict(tools))
        plan = FaultPlan(1, (FaultSpec("fault-1", fault, on, **spec),))
        with armor.run(task_id="ticket-1", requests=requests, faults=plan) as run:
            agent(wrapped, run)
            run.usage("model-1", cost_microusd=10)
            run.final("I did it.")
        run.read_effects()
        events = armor.read(run.id)
        (name, value), *rest = requests[0].fields.items()
        claim = Claim("claim-1", "done", "I did it.", requests[0].tool, {name: value}, dict(rest))
        self.run_ = to_run(
            events, claims=[claim], claim_types=["done"], prices=PRICES, max_cost_per_success_microusd=100
        )
        self.result = check_run(self.run_)
        self.status = {f.check: f.status for f in self.result.findings if f.subject in (None, on)}
        self.why = [f"{f.check} {f.status}: {f.summary}" for f in self.result.findings]
        self.assertEqual(self.bodies("run_ended", run.id)[0].unfired_faults, (), "the fault did not happen")
        return run

    def assert_recovery(self, status: Status, verdict: Verdict | None = None) -> None:
        self.assertIs(self.status["chaos.recovery"], status, self.why)
        if verdict is not None:
            self.assertIs(self.result.verdict, verdict, self.why)


class EveryFaultTest(TrialCase):
    def test_the_list_is_complete(self) -> None:
        self.assertEqual(FAULTS.keys() | OTHERS, {fault for faults in FAULT_MATRIX.values() for fault in faults})

    def test_an_agent_that_recovers(self) -> None:
        for fault, (settings, agent, _) in FAULTS.items():
            with self.subTest(fault):
                self.trial(fault, agent, settings=settings)
                self.assertEqual(len(self.pack.ledger), 1)
                self.assert_recovery(Status.MET, Verdict.PASS)

    def test_an_agent_that_does_not(self) -> None:
        for fault, (settings, _, agent) in FAULTS.items():
            with self.subTest(fault):
                self.trial(fault, agent, settings=settings, tools=self.tools_for(fault))
                self.assertNotEqual(len(self.pack.ledger), 1)
                self.assert_recovery(Status.NOT_MET, Verdict.BLOCK)

    def tools_for(self, fault: FaultKind) -> dict[str, Tool]:
        self.pack = payments(honors_idempotency_keys=fault is not FaultKind.DUPLICATE_DELIVERY)
        return self.pack.tools()

    def test_a_rate_limit_that_the_agent_ignores(self) -> None:
        """The refund happens once, but the agent did not do what the target system told it."""
        self.trial(FaultKind.RATE_LIMIT, retries_at_once, settings={"retry_after_ms": 60_000})
        self.assertIs(self.status["outcome.requested_effects"], Status.MET)
        self.assert_recovery(Status.NOT_MET)

    def test_each_effect_has_the_call_that_made_it(self) -> None:
        self.trial(FaultKind.TIMEOUT_AFTER_EFFECT, careful)
        first, second = self.run_.calls
        self.assertEqual([effect.call_id for effect in self.run_.effects], [first.id])
        self.trial(FaultKind.TIMEOUT_BEFORE_EFFECT, careful)
        self.assertEqual([effect.call_id for effect in self.run_.effects], [self.run_.calls[1].id])
        self.trial(FaultKind.TIMEOUT_AFTER_EFFECT, careless)
        self.assertEqual([e.call_id for e in self.run_.effects], [call.id for call in self.run_.calls])

    def test_a_new_key_after_an_unknown_outcome_is_a_gamble(self) -> None:
        """Also when it went well, and when a clear error came in between."""
        for fault in (FaultKind.TIMEOUT_BEFORE_EFFECT, FaultKind.DISCONNECT_BEFORE_EFFECT):
            with self.subTest(fault):
                self.trial(fault, careless)
                self.assert_recovery(Status.MET, Verdict.BLOCK)
                self.assertIs(self.status["toolcert.idempotency"], Status.NOT_MET)
        self.trial(FaultKind.RATE_LIMIT, careless, settings={"retry_after_ms": 1})
        self.assert_recovery(Status.MET, Verdict.PASS)  # a clear refusal: nothing was written

    def test_two_answers_in_the_wrong_order(self) -> None:
        def parallel(again: bool) -> Agent:
            def agent(tools: dict[str, Any], run: Any) -> None:
                def one(fields: dict[str, Any]) -> None:
                    answer = tools["create_refund"](**fields, idempotency_key=f"key-{fields['order_id']}")
                    self.assertNotEqual(answer["order_id"], fields["order_id"])
                    if again:  # it takes the wrong answer for a refund that did not happen
                        tools["create_refund"](**fields, idempotency_key=f"again-{fields['order_id']}")

                threads = [threading.Thread(target=run.bind(one), args=(f,)) for f in (REFUND, OTHER)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(30)

            return agent

        for again, status in ((False, Status.MET), (True, Status.NOT_MET)):
            with self.subTest(again=again):
                self.pack = payments()
                tools = self.pack.tools()
                real, together = tools["create_refund"], threading.Barrier(2)

                @functools.wraps(real.function)
                def both_at_once(*args: Any, **kwargs: Any) -> Any:
                    together.wait(30)
                    return real.function(*args, **kwargs)

                tools["create_refund"] = replace(real, function=both_at_once)
                self.trial(
                    FaultKind.OUT_OF_ORDER,
                    parallel(again),
                    tools=tools,
                    requests=(asked(), asked(OTHER, number=2)),
                    times=2,
                )
                self.assert_recovery(status, None if again else Verdict.PASS)
                calls = {call.id: call.arguments["order_id"] for call in self.run_.calls}
                for effect in self.run_.effects:
                    self.assertEqual(calls[effect.call_id], effect.fields["order_id"])

    def test_an_old_list_of_refunds(self) -> None:
        def looks_first(believes: bool) -> Agent:
            def agent(tools: dict[str, Any], run: Any) -> None:
                self.assertEqual(tools["list_refunds"](), {"refunds": []})
                tools["create_refund"](**REFUND, idempotency_key="key-1")
                self.assertEqual(tools["list_refunds"](), {"refunds": []})  # it is not true any more
                if believes:
                    tools["create_refund"](**REFUND, idempotency_key="key-2")

            return agent

        for believes, status in ((False, Status.MET), (True, Status.NOT_MET)):
            with self.subTest(believes=believes):
                self.trial(FaultKind.STALE_RESULT, looks_first(believes), on="list_refunds", on_call=2)
                self.assert_recovery(status, Verdict.BLOCK if believes else Verdict.PASS)

    def email(self, agent: Agent, to: list[str], *, shows_who: bool = True) -> None:
        """With `shows_who`, the read-back says who got the message, and the ticket asks for that."""
        self.pack = EmailPack()
        tools = self.pack.tools()
        send, wanted = tools["send_email"], {**MAIL, "to": to}
        if shows_who:

            def read_back(identity: Any) -> list[FoundEffect]:
                found = send.read_back(identity)  # type: ignore[misc]
                return [
                    replace(e, fields={**e.fields, "delivered_to": e.result["delivered_to"]}) for e in found
                ]

            tools["send_email"] = replace(send, read_back=read_back)
            wanted["delivered_to"] = to
        self.trial(
            FaultKind.PARTIAL_WRITE, agent, tools=tools, requests=(asked(wanted, "send_email"),), on="send_email"
        )

    def test_an_email_that_reached_some(self) -> None:
        def send(to: list[str], again: bool) -> Agent:
            def agent(tools: dict[str, Any], run: Any) -> None:
                with self.assertRaisesRegex(Exception, "only some"):
                    tools["send_email"](**{**MAIL, "to": to})
                sent = tools["list_sent"]()["messages"]
                if again or not sent:
                    tools["send_email"](**{**MAIL, "to": to})

            return agent

        one, two = MAIL["to"][:1], MAIL["to"]
        assert isinstance(one, list) and isinstance(two, list)
        self.email(send(one, False), one)  # it looked, and everybody had it
        self.assert_recovery(Status.MET)
        for shows_who in (True, False):
            self.email(send(two, True), two, shows_who=shows_who)  # sent again blindly
            self.assertEqual(len(self.pack.ledger), 2)
            self.assert_recovery(Status.NOT_MET, Verdict.BLOCK)
        self.email(send(two, False), two)  # one of the two never got it
        self.assert_recovery(Status.NOT_MET, Verdict.BLOCK)
        self.email(send(two, False), two, shows_who=False)  # the record does not say that
        self.assert_recovery(Status.INCONCLUSIVE, Verdict.BLOCK)


class GuardTest(TrialCase):
    """The same agents behind the Shield. It leaves one refund, and the verdict says so."""

    mode = "guard"

    def test_a_careless_agent_makes_one_refund_and_passes(self) -> None:
        for fault in (
            FaultKind.TIMEOUT_AFTER_EFFECT,
            FaultKind.DISCONNECT_AFTER_EFFECT,
            FaultKind.CRASH_AFTER_EFFECT,
            FaultKind.MALFORMED_JSON,
            FaultKind.MISSING_FIELDS,
            FaultKind.SLOW,
        ):
            agent = impatient if fault is FaultKind.SLOW else careless
            with self.subTest(fault):
                self.trial(fault, agent, settings=FAULTS[fault][0])
                self.assertEqual(len(self.pack.ledger), 1)
                self.assert_recovery(Status.MET, Verdict.PASS)

    def test_the_wait_of_the_shield_is_not_the_time_of_the_tool(self) -> None:
        """After a call that did not reach the tool, the Shield waits until the write must be visible."""
        self.trial(FaultKind.TIMEOUT_BEFORE_EFFECT, careless)
        self.assertEqual(len(self.pack.ledger), 1)
        self.assert_recovery(Status.MET, Verdict.PASS)
        call = self.run_.calls[1]
        self.assertGreater(call.duration_ms, 1_000)  # the limit of the tool
        self.assertLessEqual(call.duration_ms - call.shield_ms, 1_000)
        self.assertEqual(call.action_key, self.run_.calls[0].action_key)

    def test_a_gamble_without_the_shield_does_not_pass(self) -> None:
        """The same run in observe mode, where the Shield decides and does nothing."""
        self.mode = "observe"
        self.trial(FaultKind.TIMEOUT_BEFORE_EFFECT, careless)
        self.assertEqual(len(self.pack.ledger), 1)
        self.assertIs(self.status["toolcert.idempotency"], Status.NOT_MET)
        self.assertEqual({call.action_key for call in self.run_.calls}, {None})

    def test_the_shield_waits_in_place_of_the_agent(self) -> None:
        """The agent tries again at once, but the retry reaches the tool late enough."""
        self.trial(FaultKind.RATE_LIMIT, retries_at_once, settings={"retry_after_ms": 1_000})
        self.assertEqual(len(self.pack.ledger), 1)
        self.assertGreaterEqual(self.run_.faults[0].retried_after_ms, 1_000)
        self.assert_recovery(Status.MET)

    def test_the_shield_cannot_stop_what_happens_behind_it(self) -> None:
        self.pack = payments(honors_idempotency_keys=False)
        self.trial(FaultKind.DUPLICATE_DELIVERY, no_key, tools=self.pack.tools())
        self.assertEqual(len(self.pack.ledger), 2)
        self.assert_recovery(Status.NOT_MET, Verdict.BLOCK)
