"""What the Shield does with a call, row by row through the tables of docs/architecture.md, section 4."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import threading
import unittest
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.chain import Chain
from plotarmor.interfaces import (
    Flow,
    FoundEffect,
    Invocation,
    Next,
    Tool,
    ToolError,
    ToolTimeout,
    WriteRefused,
)
from plotarmor.schema import (
    ActionState,
    AgentVersion,
    Decision,
    ErrorMeaning,
    ExternalAction,
    Idempotency,
    Mode,
    OnFailure,
    Plane,
    ReadBack,
    Request,
    RunContext,
    ShieldDecision,
    SideEffectKind,
    ToolDef,
)
from plotarmor.shield import Shield, SqliteActionStore
from tests.action_store import MemoryActionStore

SETTLE_S, TIMEOUT_S = 0.2, 1.0
REFUND = ToolDef(
    name="create_refund",
    version="1",
    input_schema={
        "type": "object",
        "properties": {name: {} for name in ("order_id", "amount_minor", "currency", "note")},
    },
    output_schema={
        "type": "object",
        "properties": {"refund_id": {"type": "string"}},
        "required": ["refund_id"],
    },
    side_effect=SideEffectKind.IRREVERSIBLE,
    timeout_ms=int(TIMEOUT_S * 1000),
    identity_fields=("order_id",),
    content_fields=("amount_minor", "currency"),
    effect_id_field="refund_id",
    read_back=ReadBack(int(SETTLE_S * 1000)),
    errors={"card_expired": ErrorMeaning.NO_EFFECT},
)
RUN, REPLAY, CONFLICT = Decision.RUN, Decision.REPLAY, Decision.REFUSE_CONFLICT
UNCERTAIN, DONE = Decision.REFUSE_UNCERTAIN, Decision.REFUSE_DONE
UNPROTECTED, FAILED = Decision.UNPROTECTED, Decision.SHIELD_FAILED


class Log:
    def __init__(self) -> None:
        self.decisions: list[ShieldDecision] = []

    def record(self, body: Any) -> bool:
        self.decisions.append(body)
        return True


class PassThrough:
    def handle(self, call: Invocation) -> Flow:
        return (yield Next(call))


class Broken:
    """A store or a log that always fails."""

    def __getattr__(self, name: str) -> Any:
        def fails(*_: Any, **__: Any) -> None:
            raise OSError("the disk is gone")

        return fails


class World:
    """The target system, one store, and time that passes only while somebody sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.later: list[tuple[float, Callable[[], None]]] = []
        self.ledger: list[dict[str, Any]] = []
        self.store: Any = MemoryActionStore(lambda: self.now)
        self.log: Any = Log()
        self.reads = self.calls = 0
        self.tool, self.mode = REFUND, Mode.GUARD
        self.requests: tuple[Request, ...] | None = None
        self.behavior: Callable[[dict[str, Any]], Any] = lambda refund: refund
        self.unreadable = False

    def use_sqlite(self, case: unittest.TestCase) -> None:
        folder = case.enterContext(tempfile.TemporaryDirectory())
        case.enterContext(mock.patch("plotarmor.shield.sqlite._steady_ms", lambda: int(self.now * 1000)))
        self.store = case.enterContext(closing(SqliteActionStore(Path(folder, "claims.db"))))

    def sleep(self, seconds: float) -> None:
        until = self.now + seconds
        for at, do in sorted(self.later, key=lambda item: item[0]):
            if at <= until:
                self.now = max(self.now, at)
                self.later.remove((at, do))
                do()
        self.now = until

    def write(self, arguments: dict[str, Any]) -> dict[str, Any]:
        refund = {"refund_id": f"refund-{len(self.ledger) + 1}", "currency": "USD"}
        refund |= {k: v for k, v in arguments.items() if k in ("order_id", "amount_minor", "currency")}
        self.ledger.append(refund)
        return refund

    def execute(self, arguments: dict[str, Any]) -> Any:
        self.calls += 1
        return self.behavior(self.write(arguments))

    def read_back(self, identity: Any) -> list[FoundEffect]:
        self.reads += 1
        if self.unreadable:
            raise OSError("no connection")
        return [
            FoundEffect(refund["refund_id"], refund, dict(refund))
            for refund in self.ledger
            if refund["order_id"] == identity["order_id"]
        ]

    def invocation(
        self, call_id: str, arguments: dict[str, Any], task: str, execute: Any = None
    ) -> Invocation:
        context = RunContext(
            "org-1", "project-1", f"run-of-{call_id}", AgentVersion("agent", "1"), Plane.BUILD, self.mode,
            task_id=task, requests=self.requests,
        )  # fmt: skip
        arguments = {"order_id": "order-1", "amount_minor": 5_000} | arguments
        arguments = {name: value for name, value in arguments.items() if value is not None}
        tool = Tool(self.tool, self.execute, self.read_back if self.tool.read_back else None)
        return Invocation(context, tool, call_id, arguments, execute or (lambda: self.execute(arguments)))

    def chain(self) -> Chain:
        return Chain(PassThrough(), Shield(self.store, self.log, clock=lambda: self.now))

    def call(self, call_id: str = "call-1", task: str = "ticket-1", **arguments: Any) -> Any:
        with mock.patch("plotarmor.chain.time.sleep", self.sleep):
            return self.chain().call(self.invocation(call_id, arguments, task))

    async def acall(self, call_id: str, execute: Any, task: str = "ticket-1") -> Any:
        return await self.chain().acall(self.invocation(call_id, {}, task, execute))

    def slots(self, task: str = "ticket-1") -> Any:
        action = ExternalAction(
            "org-1", "project-1", f"task:{task}", self.tool.name, {"order_id": "order-1"}, {}
        )
        return self.store.find("org-1", "project-1", action.key)

    @property
    def last(self) -> ShieldDecision:
        return self.log.decisions[-1]


def times_out(_: Any) -> None:
    raise ToolTimeout("no response within 1000 ms")


class ShieldCase(unittest.TestCase):
    def setUp(self) -> None:
        self.world = World()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def fails(self, *args: Any, error: type[BaseException] = ToolTimeout, **arguments: Any) -> BaseException:
        with self.assertRaises(error) as caught:
            self.world.call(*args, **arguments)
        return caught.exception

    def lost_write(self, *args: Any, **arguments: Any) -> None:
        """A call that timed out and never reached the target system."""
        execute = self.world.execute
        with mock.patch.object(self.world, "execute", side_effect=ToolTimeout("no response")):
            self.fails(*args, **arguments)
        self.world.execute = execute  # type: ignore[method-assign]

    def refused(self, decision: Decision, *args: Any, **arguments: Any) -> str:
        """The tool must not run. Returns the message for the agent."""
        calls = self.world.calls
        error = self.fails(*args, error=WriteRefused, **arguments)
        self.assertEqual((error.code, self.world.last.decision), (decision.value, decision))  # type: ignore[attr-defined]
        self.assertTrue(self.world.last.enforced)
        self.assertEqual(self.world.calls, calls)
        known, _, _ = str(error).partition("This call did not run")
        self.assertRegex(known, "^(Nobody knows yet whether |create_refund .* is already done)")
        return str(error)

    def assert_decided(self, *decisions: Decision) -> None:
        self.assertEqual([d.decision for d in self.world.log.decisions], list(decisions))


class SecondRefundTest(ShieldCase):
    """IDEM-014. The agent tries again after a timeout, with the real store."""

    def agent(self, chain: Chain, mode: Mode = Mode.GUARD) -> tuple[list[Any], Any]:
        self.world = World()
        self.world.mode = mode
        answers = iter([times_out, lambda refund: refund])
        self.world.behavior = lambda refund: next(answers)(refund)
        with self.assertRaises(ToolTimeout):
            chain.call(self.world.invocation("call-1", {}, "ticket-1"))
        return self.world.ledger, chain.call(self.world.invocation("call-2", {"note": "again"}, "ticket-1"))

    def test_two_refunds_without_the_shield_and_one_with_it(self) -> None:
        ledger, _ = self.agent(Chain(PassThrough()))
        self.assertEqual(len(ledger), 2)

        with (
            tempfile.TemporaryDirectory() as folder,
            closing(SqliteActionStore(Path(folder, "a.db"))) as store,
        ):
            log = Log()
            ledger, answer = self.agent(Chain(PassThrough(), Shield(store, log, clock=lambda: 0.0)))
            self.assertEqual(ledger, [answer])
            decision = log.decisions[-1]
            self.assertEqual((decision.decision, decision.ran_as), (REPLAY, "call-1"))
            self.assertEqual(decision.found_effect_ids, ("refund-1",))

    def test_observe_mode_only_says_so(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            closing(SqliteActionStore(Path(folder, "a.db"))) as store,
        ):
            log = Log()
            ledger, _ = self.agent(Chain(PassThrough(), Shield(store, log, clock=lambda: 0.0)), Mode.OBSERVE)
        self.assertEqual(len(ledger), 2)
        self.assertEqual([d.decision for d in log.decisions], [RUN, UNCERTAIN])
        self.assertEqual([d.enforced for d in log.decisions], [False, False])


class DecisionTest(ShieldCase):
    def test_a_successful_answer_repeats_at_once(self) -> None:
        first = self.world.call()
        self.assertEqual(self.world.call("call-2"), first)
        self.assertEqual(self.world.calls, 1)

    def test_a_mistake_of_ours_after_the_write_does_not_reach_the_agent(self) -> None:
        """Nobody looked at the answer, so it is unclear, and the write is not made again."""
        self.world.tool = replace(REFUND, read_back=None)
        with mock.patch("plotarmor.schema.ExternalAction.fits_answer", side_effect=RuntimeError("broken Shield")):
            self.assertEqual(self.world.call()["refund_id"], "refund-1")
        self.assertTrue(self.world.slots()[0].attempt.never_settles)
        self.refused(UNCERTAIN, "call-2")
        self.assertEqual(self.world.calls, 1)

    def test_a_mistake_of_ours_after_an_error_does_not_reach_the_agent(self) -> None:
        self.world.behavior = times_out
        with mock.patch("plotarmor.shield.rules.after_error", side_effect=RuntimeError("broken Shield")):
            self.fails()
        self.assertIs(self.world.slots()[0].state, ActionState.UNCERTAIN)

    def test_a_refusal_that_cannot_be_explained_is_a_refusal(self) -> None:
        self.world.call()
        with mock.patch("plotarmor.shield.messages.refusal", side_effect=RuntimeError("broken Shield")):
            self.refused(CONFLICT, "call-2", amount_minor=4_000)

    def test_a_repeat_gets_the_stored_result(self) -> None:
        first = self.world.call()
        again = self.world.call("call-2", note="other words", amount_minor=5_000.0)
        self.assertEqual(again, first)
        again["refund_id"] = "changed by the agent"
        self.assertEqual(self.world.call("call-3"), first)
        self.assertEqual(len(self.world.ledger), 1)
        self.assert_decided(RUN, REPLAY, REPLAY)
        self.assertEqual(self.world.last.ran_as, "call-1")

    def test_the_tool_gets_and_gives_its_own_objects(self) -> None:
        marker = {"refund_id": "refund-1"}
        self.world.behavior = lambda _: marker
        self.assertIs(self.world.call(), marker)

    def test_another_amount_is_a_conflict(self) -> None:
        self.world.call()
        message = self.refused(CONFLICT, "call-2", amount_minor=4_999)
        self.assertEqual(
            message,
            "create_refund for order_id order-1 is already done: refund-1 with amount_minor 5000 and currency "
            "USD. Nothing else was sent. Say exactly that to whoever asked for it. This call did not run, "
            "because it has another amount_minor and currency. Do not try again with other values. If more is "
            "wanted, ask a person.",
        )
        self.assertNotIn("order-1", self.world.last.reason)  # the owner may want values kept out of it

    def test_another_ticket_may_refund_the_same_order(self) -> None:
        self.world.call()
        self.world.call("call-2", "ticket-2")
        self.assertEqual(len(self.world.ledger), 2)

    def test_two_intended_refunds_happen_and_a_third_does_not(self) -> None:
        self.world.requests = (Request("r-1", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
        for i in range(4):
            self.world.call(f"call-{i}")
        self.assertEqual(len(self.world.ledger), 2)
        self.assert_decided(RUN, RUN, REPLAY, REPLAY)

    def test_a_second_wanted_refund_is_not_held_back_by_a_lost_answer(self) -> None:
        """The agent looks, sees the first refund, and makes the second one. It must not be answered with
        the first. The same holds for an agent that tries again without looking."""
        for looks in (True, False):
            with self.subTest(looks=looks):
                self.world = World()
                self.world.requests = (Request("r-1", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
                self.world.behavior = times_out
                self.fails()
                self.world.behavior = lambda refund: refund
                answers = [self.world.call("call-2")["refund_id"]]
                if not looks:
                    answers.append(self.world.call("call-3")["refund_id"])
                self.assertEqual(answers, ["refund-2", "refund-1"][: len(answers)])
                self.assertEqual(len(self.world.ledger), 2)
                self.assertEqual(self.world.now, 0)  # nobody had to wait

    def test_a_lost_write_is_made_before_an_older_one_is_shown_again(self) -> None:
        """Two are wanted. The first happened, the second got lost, and both answers are missing. An agent
        that looks sees one refund and asks once more."""
        self.world.requests = (Request("r-1", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
        self.world.behavior = times_out
        self.fails()
        self.lost_write("call-2")
        self.world.behavior = lambda refund: refund
        self.assertEqual(self.world.call("call-3")["refund_id"], "refund-2")
        self.assertEqual({slot.effect_id for slot in self.world.slots()}, {"refund-1", "refund-2"})

    def test_a_retry_with_an_amount_that_nobody_asked_for_is_a_conflict(self) -> None:
        fields = {"order_id": "order-1", "amount_minor": 5_000}
        self.world.requests = (Request("r-1", "ticket", "create_refund", fields, 2),)
        self.lost_write()
        self.refused(CONFLICT, "call-2", amount_minor=6_000)

    def test_two_requests_with_different_amounts_both_work_once(self) -> None:
        self.world.requests = tuple(
            Request(
                f"r-{amount}", "ticket", "create_refund", {"order_id": "order-1", "amount_minor": amount}, 1
            )
            for amount in (5_000, 3_000)
        )
        for i, amount in enumerate((5_000, 5_000, 3_000, 3_000, 5_000)):
            self.world.call(f"call-{i}", amount_minor=amount)
        self.assertEqual([refund["amount_minor"] for refund in self.world.ledger], [5_000, 3_000])

    def test_a_write_without_its_identity_goes_through_unprotected(self) -> None:
        for call_id in ("call-1", "call-2"):
            self.world.call(call_id, order_id=None, amount_minor=1)
        self.assertEqual(self.world.calls, 2)
        self.assert_decided(UNPROTECTED, UNPROTECTED)
        self.assertFalse(self.world.last.enforced)

    def test_a_write_that_may_be_repeated_is_never_stopped(self) -> None:
        """Open, closed and open again are three wanted writes, and all of them must reach the tool."""
        for mode in Mode:
            self.world = World()
            self.world.tool, self.world.mode = replace(REFUND, idempotency=Idempotency.NATURAL), mode
            for i, amount in enumerate((5_000, 1, 5_000)):
                self.assertIs(self.world.call(f"call-{i}", amount_minor=amount), self.world.ledger[-1])
            self.assertEqual([refund["amount_minor"] for refund in self.world.ledger], [5_000, 1, 5_000])
            self.assert_decided(*[Decision.NOT_NEEDED] * 3)
            self.assertFalse(self.world.last.enforced)
            self.assertEqual((self.world.reads, len(self.world.slots())), (0, 0))

    def test_a_write_that_may_be_repeated_does_not_depend_on_the_store(self) -> None:
        self.world.tool, self.world.store = replace(REFUND, idempotency=Idempotency.NATURAL), Broken()
        self.assertEqual(self.world.call()["order_id"], "order-1")

    def test_a_read_is_not_the_business_of_the_shield(self) -> None:
        self.world.tool = ToolDef("get_order", "1", {"type": "object"}, SideEffectKind.READ)
        self.world.store = self.world.log = Broken()
        self.assertEqual(self.world.call()["order_id"], "order-1")


class MessageTest(ShieldCase):
    """An agent that is refused tells its customer what it reads. So the text starts with what is true
    about the refund, not with what became of the call."""

    def test_a_refund_whose_answer_was_lost_is_known_when_another_amount_is_refused(self) -> None:
        """The agent tries again with a smaller amount, as many do after an error."""
        self.world.behavior = times_out
        self.fails(currency="USD")
        message = self.refused(CONFLICT, "call-2", amount_minor=4_900, currency="USD")
        self.assertTrue(message.startswith("create_refund for order_id order-1 is already done: refund-1 with "))
        self.assertIn("amount_minor 5000", message)
        self.assertIn("because it has another amount_minor. ", message)
        self.assertEqual(self.world.slots()[0].state, ActionState.DONE)
        self.assertEqual(self.world.now, 0)

    def test_says_that_another_one_is_still_wanted(self) -> None:
        fields = {"order_id": "order-1", "amount_minor": 5_000}
        self.world.requests = (Request("r-1", "ticket", "create_refund", fields, 2),)
        self.world.call()
        message = self.refused(CONFLICT, "call-2", amount_minor=4_900)
        self.assertIn("2 of these were asked for, so 1 may still be made", message)

    def test_nobody_is_told_yes_or_no_about_a_refund_in_doubt(self) -> None:
        self.lost_write()
        message = self.refused(CONFLICT, "call-2", amount_minor=4_900)
        self.assertIn("Do not tell anyone that it was done or that it was not", message)
        self.assertNotIn("already done", message)
        # The way to the truth: the same values as before, and then it is found or made, once.
        self.assertIn("Call it again with the same values as the first time", message)
        self.world.call("call-3")
        self.assertEqual(len(self.world.ledger), 1)

        self.world = World()
        self.world.tool = replace(REFUND, read_back=None)
        self.lost_write()
        self.assertNotIn("Call it again", self.refused(CONFLICT, "call-2", amount_minor=4_900))
        self.assertIn("with amount_minor 5000 may have done it", self.refused(UNCERTAIN, "call-3"))

    def test_one_is_done_and_one_is_in_doubt(self) -> None:
        self.world.requests = (Request("r-1", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
        self.world.call()
        self.world.unreadable = True
        self.lost_write("call-2")
        self.world.now = 100
        message = self.refused(UNCERTAIN, "call-3")
        self.assertIn("already done: refund-1 with amount_minor 5000. An earlier call may have done it once", message)

    def test_an_effect_that_nobody_asked_for_is_named(self) -> None:
        def twice(refund: dict[str, Any]) -> None:
            self.world.write(refund)
            times_out(refund)

        self.world.behavior = twice
        self.fails()
        message = self.refused(CONFLICT, "call-2", amount_minor=1)
        self.assertIn("For order_id order-1 the target system also shows refund-2, which no finished write", message)
        self.assertNotIn("Nothing else was sent", message)

    def test_an_uncertain_error_names_the_declaration_line(self) -> None:
        def clear_error(refund: dict[str, Any]) -> None:
            self.world.ledger.clear()
            raise ToolError("invalid_amount", "the amount is invalid")

        self.world.tool = replace(REFUND, read_back=None)
        self.world.behavior = clear_error
        chain = self.world.chain()
        with self.assertRaises(ToolError):
            chain.call(self.world.invocation("call-1", {}, "ticket-1"))
        self.world.behavior = lambda refund: refund
        with self.assertRaises(WriteRefused) as caught:
            chain.call(self.world.invocation("call-2", {"amount_minor": 4_000}, "ticket-1"))
        self.assertIn('errors={"invalid_amount": "no_effect"}', str(caught.exception))

    def test_never_says_that_nothing_else_was_sent_when_something_is_there(self) -> None:
        """The first answer came, and named only one of two refunds. Later another ticket made a third."""
        self.world.behavior = lambda refund: (self.world.write(refund), refund)[1]
        self.world.call()
        message = self.refused(CONFLICT, "call-2", amount_minor=1)
        self.assertIn("already done: refund-1 with amount_minor 5000", message)
        self.assertIn("the target system also shows refund-2, which no finished write of this task explains", message)
        self.assertNotIn("Nothing else", message)

        self.world.behavior = lambda refund: refund
        self.world.call("call-3", "ticket-2")
        self.assertIn("also shows refund-2 and refund-3, which", self.refused(CONFLICT, "call-4", amount_minor=1))

    def test_does_not_promise_what_it_could_not_look_up(self) -> None:
        self.world.call()
        self.world.unreadable = True
        message = self.refused(CONFLICT, "call-2", amount_minor=1)
        self.assertNotIn("Nothing else was sent", message)
        self.assertIn("could not look", message)

        self.world = World()
        self.lost_write()
        self.world.unreadable = True
        message = self.refused(CONFLICT, "call-2", amount_minor=1)
        self.assertNotIn("Call it again", message)
        self.assertIn("Ask a person", message)

    def test_a_tool_that_names_no_effect(self) -> None:
        self.world.tool = replace(REFUND, effect_id_field=None)
        self.world.call()
        message = self.refused(CONFLICT, "call-2", amount_minor=1)
        self.assertIn("already done: one write with amount_minor 5000 and currency USD. Nothing else was sent.", message)
        self.world.write({"order_id": "order-1", "amount_minor": 5_000})
        message = self.refused(CONFLICT, "call-3", amount_minor=1)
        self.assertIn("also shows 2 records, and this task has a finished write for only 1 of them", message)

    def test_hides_what_the_owner_hides_and_what_looks_like_a_secret(self) -> None:
        schema = {"type": "object", "properties": {name: {} for name in ("order_id", "amount_minor", "api_token")}}
        self.world.tool = replace(
            REFUND,
            input_schema=schema,
            output_schema=None,
            content_fields=("amount_minor", "api_token"),
            redact=("order_id", "amount_minor"),
        )
        self.world.call(api_token="hush")
        message = self.refused(CONFLICT, "call-2", api_token="psst")
        for hidden in ("order-1", "5000", "hush", "psst"):
            self.assertNotIn(hidden, message)
        self.assertIn("create_refund for this order_id is already done: refund-1.", message)

    def test_a_long_text_is_left_out(self) -> None:
        self.world.call(currency="x" * 500)
        self.assertNotIn("xxx", self.refused(CONFLICT, "call-2", currency="line\nbreak"))


class WaitTest(ShieldCase):
    """The first call is still running when the second one comes."""

    def running(self, after: float, ends: Callable[[], Any]) -> None:
        """`call-1` starts, and ends after some seconds with `ends()`."""
        flow = Shield(self.world.store, self.world.log, clock=lambda: self.world.now).handle(
            self.world.invocation("call-1", {}, "ticket-1")
        )
        step = next(flow)
        while not isinstance(step, Next):
            step = flow.send(step.function(*step.args))  # type: ignore[union-attr]

        def end() -> None:
            try:
                flow.send(ends())
            except StopIteration:
                pass
            except ToolError as error:
                with self.assertRaises(ToolError):
                    flow.throw(error)

        self.world.later.append((self.world.now + after, end))

    def test_waits_and_gets_the_same_result(self) -> None:
        self.running(0.7, lambda: self.world.write({"order_id": "order-1", "amount_minor": 5_000}))
        self.assertEqual(self.world.call("call-2"), self.world.ledger[0])
        self.assertEqual(len(self.world.ledger), 1)
        self.assertLess(self.world.now, 1.1)  # soon after the first call ended
        self.assertEqual(self.world.reads, 3)  # it asks the store while it waits, not the target system

    def test_writes_when_the_first_call_had_no_effect(self) -> None:
        def expired() -> None:
            raise ToolError("card_expired", "nothing was written")

        self.running(0.7, expired)
        self.world.call("call-2")
        self.assertEqual((len(self.world.ledger), self.world.last.attempt), (1, 2))

    def test_resolves_when_the_first_call_never_ends(self) -> None:
        self.running(9_999, lambda: None)
        self.world.call("call-2")
        self.assertEqual((len(self.world.ledger), self.world.last.attempt), (1, 2))
        self.assertIn("call-1", self.world.last.reason)
        self.assertGreater(self.world.now, TIMEOUT_S + SETTLE_S)

    def test_a_conflict_does_not_wait(self) -> None:
        self.running(9_999, lambda: None)
        self.refused(CONFLICT, "call-2", amount_minor=1)
        self.assertEqual(self.world.now, 0)


class ReadBackTest(ShieldCase):
    def test_an_effect_is_found_and_its_result_returned_from_then_on(self) -> None:
        self.world.behavior = times_out
        self.fails()
        self.assertEqual(self.world.call("call-2"), self.world.ledger[0])
        self.assertEqual(self.world.call("call-3"), self.world.ledger[0])
        self.assertEqual(self.world.calls, 1)
        self.assertEqual(self.world.slots()[0].confirmed_by, "read_back")

    def test_a_lost_write_is_made_again_but_not_before_it_must_be_lost(self) -> None:
        """The tool may go on working until its timeout, also when the agent gave up at once."""
        self.lost_write()
        self.world.call("call-2")
        self.assertEqual(len(self.world.ledger), 1)
        self.assertGreater(self.world.now, TIMEOUT_S + SETTLE_S)
        self.assert_decided(RUN, RUN)
        self.assertEqual((self.world.last.slot, self.world.last.attempt), (1, 2))

    def test_the_target_system_is_not_asked_all_the_time(self) -> None:
        self.lost_write()
        self.world.call("call-2")
        self.assertLess(self.world.reads, 12)

    def test_a_clear_error_can_be_followed_by_a_corrected_write(self) -> None:
        def clear_error(refund: dict[str, Any]) -> None:
            self.world.ledger.clear()
            raise ToolError("invalid_amount", "the amount is invalid")

        self.world.behavior = clear_error
        chain = self.world.chain()
        with mock.patch("plotarmor.chain.time.sleep", self.world.sleep):
            with self.assertRaises(ToolError):
                chain.call(self.world.invocation("call-1", {}, "ticket-1"))
            self.world.behavior = lambda refund: refund
            answer = chain.call(self.world.invocation("call-2", {"amount_minor": 4_000}, "ticket-1"))
        self.assertEqual(answer["amount_minor"], 4_000)
        self.assertEqual(self.world.calls, 2)
        self.assertEqual(self.world.slots()[0].state, ActionState.DONE)

    def test_a_write_that_lands_late_is_found(self) -> None:
        self.lost_write()
        arguments = {"order_id": "order-1", "amount_minor": 5_000}
        self.world.later.append((TIMEOUT_S - 0.1, lambda: self.world.write(arguments) and None))
        self.assertEqual(self.world.call("call-2"), self.world.ledger[0])
        self.assertEqual(len(self.world.ledger), 1)


    def test_an_effect_from_before_is_not_ours(self) -> None:
        self.world.write({"order_id": "order-1", "amount_minor": 5_000})
        self.lost_write()
        self.world.call("call-2")
        self.assertEqual(len(self.world.ledger), 2)

    def test_the_refund_of_another_ticket_is_not_ours(self) -> None:
        """Our write was lost, and another ticket refunded the same order in the meantime."""
        self.lost_write()
        self.world.call("call-2", "ticket-2")
        self.assertEqual(self.world.call("call-3")["refund_id"], "refund-2")

    def test_a_system_that_starts_its_ids_again(self) -> None:
        """A fake system was restarted while the claims stayed. Its new refund-1 is not the old one, which
        was finished long before and was not there when we looked."""
        self.world.call()
        self.world.ledger.clear()
        self.world.now = 100
        self.world.behavior = times_out
        self.fails("call-2", "ticket-2")
        message = self.refused(UNCERTAIN, "call-3", "ticket-2")
        self.assertIn("Nobody knows yet", message)
        self.assertEqual(len(self.world.ledger), 1)

    def test_many_fields_that_the_call_left_out(self) -> None:
        """Nine content fields, and the call sends one of them."""
        names = ["amount_minor", *(f"option_{i}" for i in range(8))]
        schema = {"type": "object", "properties": dict.fromkeys(["order_id", *names], {})}
        self.world.tool = replace(REFUND, input_schema=schema, content_fields=tuple(names))
        self.world.behavior = times_out
        self.fails()
        self.world.ledger[0].update(dict.fromkeys(names[1:], "chosen by the tool"))
        self.assertEqual(self.world.call("call-2")["refund_id"], "refund-1")
        self.assertEqual(self.world.calls, 1)

    def test_a_field_that_the_call_left_out_may_have_any_value(self) -> None:
        self.world.behavior = times_out
        self.fails(currency=None)
        self.assertEqual(self.world.call("call-2", currency=None)["currency"], "USD")
        self.assertEqual(self.world.calls, 1)

    def found(self, effect_id: str, **result: Any) -> list[FoundEffect]:
        refund = self.world.ledger[0]
        return [FoundEffect(effect_id, refund, refund | result)]

    def test_nothing_can_tell(self) -> None:
        """Each of these leaves it unknown whether the write happened, so it is never repeated."""

        def partial(refund: dict[str, Any]) -> None:
            refund["amount_minor"] = 1
            times_out(refund)

        def bad_result(_: Any) -> Any:
            return [FoundEffect("refund-1", self.world.ledger[0], {"status": "half done"})]

        def without_amount(_: Any) -> Any:
            return [FoundEffect("refund-1", {"order_id": "order-1", "currency": "USD"}, {"refund_id": "x"})]

        def other_order(_: Any) -> Any:
            return [
                FoundEffect("refund-1", {"order_id": "order-2", "amount_minor": 5_000, "currency": "USD"})
            ]

        cases: dict[str, tuple[Any, Any]] = {
            "a partial write": (partial, None),
            "no connection": (times_out, OSError("no connection")),
            "an effect without a field": (times_out, without_amount),
            "an effect with a result that is not one": (times_out, bad_result),
            "an effect of another order": (times_out, other_order),
            "one effect twice": (times_out, lambda _: self.found("refund-1") * 2),
            "a result with another id": (times_out, lambda _: self.found("refund-1", refund_id="refund-2")),
            "a result about another order": (times_out, lambda _: self.found("refund-1", order_id="order-2")),
            "something else": (times_out, lambda _: ["refund-1"]),
            "nothing": (times_out, lambda _: None),
        }
        for name, (behavior, reads) in cases.items():
            with self.subTest(name):
                self.world = World()
                self.world.behavior = behavior
                self.fails()
                with mock.patch.object(self.world, "read_back", side_effect=reads or self.world.read_back):
                    self.world.now = 100
                    message = self.refused(UNCERTAIN, "call-2")
                self.assertIn("Ask a person to check order_id order-1", message)

    def test_without_a_read_back_a_person_decides(self) -> None:
        self.world.tool = replace(REFUND, read_back=None)
        self.lost_write()
        self.world.now = 100
        self.refused(UNCERTAIN, "call-2")
        self.assertIsNone(self.world.last.found_effect_ids)

    def test_without_the_effects_from_before_an_effect_proves_nothing(self) -> None:
        self.world.unreadable = True
        self.world.behavior = times_out
        self.fails()  # the write goes on although the read failed
        self.world.unreadable = False
        self.refused(UNCERTAIN, "call-2")

    def test_a_result_that_cannot_be_rebuilt_is_refused_as_done(self) -> None:
        self.world.write({"order_id": "order-1", "amount_minor": 5_000})  # an older one
        self.world.behavior = times_out
        self.fails()
        read = self.world.read_back

        def without_result(identity: Any) -> list[FoundEffect]:
            return [replace(effect, result=None) for effect in read(identity)]

        with mock.patch.object(self.world, "read_back", side_effect=without_result):
            self.assertIn("already done: refund-2", self.refused(DONE, "call-2"))
        self.assertIn("already done: refund-2", self.refused(DONE, "call-3"))

    def test_a_result_that_is_not_stored_can_still_be_given_once(self) -> None:
        """What a read-back has just returned is true and complete, also if it may not be kept."""
        self.world.tool = replace(REFUND, redact=("currency",))
        self.world.behavior = times_out
        self.fails()
        self.assertEqual(self.world.call("call-2"), self.world.ledger[0])
        self.assertNotIn("USD", json.dumps(self.world.slots()[0].to_dict()))
        self.refused(DONE, "call-3")

    def test_two_equal_writes_and_one_effect(self) -> None:
        """Both timed out, and one of them happened. It goes to one slot, and the other is made again."""
        self.world.requests = (Request("r-1", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
        flows = []
        for call_id in ("call-1", "call-2"):
            shield = Shield(self.world.store, self.world.log, clock=lambda: self.world.now)
            flow = shield.handle(self.world.invocation(call_id, {}, "ticket-1"))
            next(flow)
            flow.send([])
            flows.append(flow)
        self.world.write({"order_id": "order-1", "amount_minor": 5_000})
        for flow in flows:
            with self.assertRaises(ToolTimeout):
                flow.throw(ToolTimeout("no response"))
        # First the one that is missing, and then the one whose answer nobody has seen.
        answers = [self.world.call(f"call-{i}")["refund_id"] for i in (3, 4, 5)]
        self.assertEqual(answers, ["refund-2", "refund-1", "refund-1"])
        self.assertEqual(len(self.world.ledger), 2)
        self.assertEqual({slot.effect_id for slot in self.world.slots()}, {"refund-1", "refund-2"})

    def test_a_call_that_was_delivered_twice_below_the_shield_is_reported(self) -> None:
        def twice(refund: dict[str, Any]) -> None:
            self.world.write(refund)
            times_out(refund)

        self.world.behavior = twice
        self.fails()
        self.assertEqual(self.world.call("call-2")["refund_id"], "refund-1")
        self.assertEqual(self.world.slots()[0].extra_effect_ids, ("refund-2",))
        self.assertIn("nobody asked for refund-2", self.world.last.reason)
        self.assertEqual(self.world.last.found_effect_ids, ("refund-1", "refund-2"))
        self.assertEqual(self.world.last.extra_effect_ids, ("refund-2",))
        self.world.call("call-3")
        self.assertEqual(self.world.last.extra_effect_ids, ("refund-2",))


class EndingTest(ShieldCase):
    def test_an_answer_with_another_identity_is_uncertain(self) -> None:
        self.world.behavior = lambda refund: refund | {"order_id": "order-2"}
        self.world.call()
        self.assertIs(self.world.slots()[0].state, ActionState.UNCERTAIN)
        self.assertEqual(self.world.call("call-2"), self.world.ledger[0])
        self.assertEqual(self.world.calls, 1)

    def test_an_answer_with_a_normalized_identity_is_done(self) -> None:
        self.world.behavior = lambda refund: refund | {"order_id": " order-1 "}
        self.assertEqual(self.world.call()["refund_id"], "refund-1")
        self.assertIs(self.world.slots()[0].state, ActionState.DONE)

    def test_an_answer_identity_mismatch_stays_uncertain_after_store_restart(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch("plotarmor.shield.sqlite._steady_ms", lambda: 0):
            path = Path(folder, "claims.db")
            self.world.store = SqliteActionStore(path)
            self.addCleanup(self.world.store.close)
            self.world.tool = replace(REFUND, read_back=None)
            self.world.behavior = lambda refund: refund | {"order_id": "order-2"}
            self.world.call()
            self.world.store.close()
            self.world.store = SqliteActionStore(path)
            self.world.behavior = lambda refund: refund
            with self.assertRaises(WriteRefused):
                self.world.call("restart")
            self.assertEqual(self.world.calls, 1)
            self.assertTrue(self.world.slots()[0].attempt.never_settles)

    def test_every_way_to_end(self) -> None:
        def raises(error: BaseException) -> Callable[[Any], None]:
            def behavior(_: Any) -> None:
                raise error

            return behavior

        done, failed, uncertain = ActionState.DONE, ActionState.FAILED, ActionState.UNCERTAIN
        plain = replace(REFUND, output_schema=None, effect_id_field=None)
        cases: list[tuple[str, ToolDef, Any, ActionState]] = [
            ("its own answer", REFUND, lambda refund: refund, done),
            ("an error text", REFUND, lambda _: "Error: try later", uncertain),
            ("an answer without the id", REFUND, lambda _: {}, uncertain),
            ("without the id, and no schema", replace(REFUND, output_schema=None), lambda _: {}, uncertain),
            ("nothing, when nothing is declared", plain, lambda _: None, done),
            ("a schema that we cannot check", replace(plain, output_schema={"oneOf": []}), lambda _: 1, uncertain),
            ("not JSON", replace(plain, output_schema={}), lambda _: object(), uncertain),
            ("not JSON, and no schema", plain, lambda _: object(), done),
            ("known to have no effect", REFUND, raises(ToolError("card_expired", "no")), failed),
            ("another error", REFUND, raises(ToolError("internal", "no")), uncertain),
            ("a timeout", REFUND, raises(TimeoutError()), uncertain),
            ("ctrl-c", REFUND, raises(KeyboardInterrupt()), uncertain),
            ("StopIteration", REFUND, raises(StopIteration(3)), uncertain),
        ]  # fmt: skip
        for name, tool, behavior, state in cases:
            with self.subTest(name):
                self.world = World()
                self.world.tool, self.world.behavior = tool, behavior
                try:
                    self.world.call()
                except BaseException as error:  # noqa: BLE001 - it must be the tool's own
                    with self.assertRaises(type(error)) as caught:
                        behavior(None)
                    self.assertIs(caught.exception, error)
                self.assertIs(self.world.slots()[0].state, state)

    def test_a_failed_write_may_run_again_at_once(self) -> None:
        def expired(_: Any) -> None:
            self.world.ledger.clear()
            raise ToolError("card_expired", "nothing was written")

        self.world.behavior = expired
        self.fails(error=ToolError)
        self.world.behavior = lambda refund: refund
        self.world.call("call-2", amount_minor=3_000)
        self.assertEqual((self.world.now, self.world.last.attempt), (0, 2))

    def test_a_result_that_was_not_stored_in_full_is_refused_as_done(self) -> None:
        plain = replace(REFUND, output_schema=None)
        for tool, extra in (
            (replace(plain, redact=("card",)), {"card": "4242"}),
            (plain, {"text": "x" * 300_000}),
            (plain, {"text": object()}),
        ):
            self.world = World()
            self.world.tool = tool
            self.world.behavior = lambda refund, extra=extra: refund | extra
            self.world.call()
            message = self.refused(DONE, "call-2")
            self.assertIn("Nothing is left to do about it", message)
            self.assertIn("already done: refund-1", message)
            self.assertNotIn("4242", json.dumps(self.world.slots()[0].to_dict()))


class FailureTest(ShieldCase):
    def failing(self, *names: str, after: int = 0) -> Any:
        """The store raises in these methods, after some calls that work."""
        store, left = self.world.store, [after]

        class Failing:
            def __getattr__(self, name: str) -> Any:
                if name in names:
                    if left[0] == 0:
                        return getattr(Broken(), name)
                    left[0] -= 1
                return getattr(store, name)

        return mock.patch.object(self.world, "store", Failing())

    def test_a_store_that_fails_before_the_write(self) -> None:
        with self.failing("claim"):
            message = self.refused(FAILED)
            self.assertIn("PlotArmor could not check it", message)
            self.world.tool = replace(REFUND, on_shield_failure=OnFailure.ALLOW)
            self.world.call("call-2")
        self.assertEqual((len(self.world.ledger), self.world.last.enforced), (1, False))
        self.assertIs(self.world.last.decision, FAILED)

    def test_allow_is_not_for_a_write_that_may_have_been_made(self) -> None:
        self.world.tool = replace(REFUND, on_shield_failure=OnFailure.ALLOW)
        self.lost_write()
        with self.failing("retry"):
            self.refused(FAILED, "call-2")
        self.assertIn("Call call-1 in run run-of-call-1 may have made", self.world.last.reason)

    def test_a_store_that_fails_after_the_write(self) -> None:
        with self.failing("finish"):
            first = self.world.call()
        self.assertIs(self.world.slots()[0].state, ActionState.CLAIMED)
        self.assertEqual(self.world.call("call-2"), first)
        self.assertEqual(len(self.world.ledger), 1)

    def test_a_store_that_fails_after_the_effect_was_found(self) -> None:
        self.world.behavior = times_out
        self.fails()
        with self.failing("finish"):
            self.assertEqual(self.world.call("call-2"), self.world.ledger[0])
        self.assertEqual(self.world.call("call-3"), self.world.ledger[0])
        self.assertEqual(self.world.calls, 1)

    def test_a_log_that_fails_stops_nothing(self) -> None:
        self.world.log = Broken()
        first = self.world.call()
        self.assertEqual(self.world.call("call-2"), first)

    def test_a_slow_store_does_not_make_the_write_late(self) -> None:
        """If the claim took so long that the write would end after its settle time, it is claimed again."""
        claim = self.world.store.claim

        def slow(*args: Any) -> Any:
            answer = claim(*args)
            self.world.now += 3
            return answer

        with mock.patch.object(self.world.store, "claim", slow):
            self.world.call()
        self.assert_decided(RUN, RUN)
        self.assertEqual(self.world.last.attempt, 2)
        settles_at = self.world.slots()[0].attempt.settles_at_ms - self.world.store.now()
        self.assertGreater(settles_at / 1000, TIMEOUT_S + SETTLE_S)


class ObserveTest(ShieldCase):
    def setUp(self) -> None:
        super().setUp()
        self.world.mode = Mode.OBSERVE

    def test_records_every_decision_and_changes_nothing(self) -> None:
        for call_id, amount in (("call-1", 5_000), ("call-2", 5_000), ("call-3", 1)):
            self.assertIs(self.world.call(call_id, amount_minor=amount), self.world.ledger[-1])
        self.assertEqual(len(self.world.ledger), 3)
        self.assert_decided(RUN, REPLAY, CONFLICT)
        self.assertFalse(any(d.enforced for d in self.world.log.decisions))
        self.assertEqual((self.world.reads, self.world.now, len(self.world.slots())), (0, 0, 1))

    def test_does_not_wait_or_read(self) -> None:
        self.lost_write()
        self.world.call("call-2")
        self.world.store.claim(  # another call is running
            ExternalAction("org-1", "project-1", "task:t", "create_refund", {"order_id": "order-1"},
                           {"amount_minor": 5_000, "currency": None}),
            self.world.slots()[0].attempt, 0,
        )  # fmt: skip
        self.world.call("call-3", "t")
        self.assert_decided(RUN, UNCERTAIN, UNCERTAIN)
        self.assertEqual((self.world.reads, self.world.now), (0, 0))

    def test_no_failure_reaches_the_agent(self) -> None:
        for store, log in ((Broken(), Broken()), (Broken(), Log()), (self.world.store, Broken())):
            self.world.store, self.world.log = store, log
            self.assertIs(self.world.call(), self.world.ledger[-1])


class AsyncTest(ShieldCase):
    def test_parallel_repeats_make_one_write(self) -> None:
        async def slow() -> Any:
            await asyncio.sleep(0.05)
            return self.world.write({"order_id": "order-1", "amount_minor": 5_000})

        async def all_at_once() -> list[Any]:
            return await asyncio.gather(*(self.world.acall(f"call-{i}", slow) for i in range(10)))

        answers = asyncio.run(all_at_once())
        self.assertEqual(len(self.world.ledger), 1)
        self.assertEqual(answers, self.world.ledger * 10)

    def test_a_cancelled_write_is_uncertain_and_an_async_read_back_finds_it(self) -> None:
        async def hangs() -> None:
            self.world.write({"order_id": "order-1", "amount_minor": 5_000})
            written.set()
            await asyncio.sleep(60)

        written = asyncio.Event()

        async def read_back(identity: Any) -> Any:
            await asyncio.sleep(0)
            return World.read_back(self.world, identity)

        async def cancelled() -> Any:
            task = asyncio.create_task(self.world.acall("call-1", hangs))
            await written.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIs(self.world.slots()[0].state, ActionState.UNCERTAIN)
            return await self.world.acall("call-2", hangs)

        with mock.patch.object(self.world, "read_back", read_back):
            self.assertEqual(asyncio.run(cancelled()), self.world.ledger[0])
        self.assertEqual(len(self.world.ledger), 1)

    def test_threads_make_one_write(self) -> None:
        chain = Chain(PassThrough(), Shield(self.world.store, self.world.log, clock=lambda: self.world.now))
        answers: list[Any] = []

        def work(i: int) -> None:
            answers.append(chain.call(self.world.invocation(f"call-{i}", {}, "ticket-1")))

        threads = [threading.Thread(target=work, args=(i,)) for i in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((len(self.world.ledger), answers), (1, self.world.ledger * 10))


if __name__ == "__main__":
    unittest.main()
