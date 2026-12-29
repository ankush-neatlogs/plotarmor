"""Ways to get two writes, or none, out of the Shield that somebody has tried (IDEM-019 to 023).

Each was found by a review of the Shield with totals and jobs. The small worlds of test_shield.py, and of
the tests for totals and jobs, have a clock of their own, so nothing here depends on the laptop.
"""

from __future__ import annotations

import logging
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.interfaces import JobState, JobStatus, ToolError, ToolTimeout, WriteRefused
from plotarmor.passport import action_receipts
from plotarmor.runtime import Armor
from plotarmor.schema import (
    FAULT_ERRORS,
    ActionState,
    ConfirmedBy,
    Decision,
    ErrorMeaning,
    Job,
    OtherWriters,
    ReadBack,
    Request,
    Total,
)
from plotarmor.shield import SqliteActionStore, sqlite
from plotarmor.shield.messages import may_be_declared
from tests.runtime_support import MemoryEvents
from tests.test_shield import REFUND, World
from tests.test_shield_jobs import Warehouse
from tests.test_shield_totals import TOP_UP, Phones

NO_ANSWER = ToolTimeout("no response")


def wanted(tool: str, *fields: dict[str, Any], count: int = 1) -> tuple[Request, ...]:
    return tuple(Request(f"r-{i}", "ticket", tool, one, count) for i, one in enumerate(fields))


class Case(unittest.TestCase):
    world: World

    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def on_disk(self, world: World) -> None:
        """The store in a file. `restart` is another process with the same file."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patched = mock.patch.object(sqlite, "_steady_ms", lambda: int(world.now * 1000))
        patched.start()
        self.addCleanup(patched.stop)
        self.path, self.world = Path(folder.name, "claims.db"), world
        self.restart()

    def restart(self) -> None:
        self.world.store = SqliteActionStore(self.path)
        self.addCleanup(self.world.store.close)

    def say(self, chain: Any, call_id: str, execute: Callable[[], Any] | None = None, **arguments: Any) -> Any:
        """What the agent gets: the answer, or the code of the error."""
        with mock.patch("plotarmor.chain.time.sleep", self.world.sleep):
            try:
                return chain.call(self.world.invocation(call_id, arguments, arguments.pop("task", "ticket-1"), execute))
            except (ToolError, WriteRefused) as error:
                return error.code


class RefundTest(Case):
    def setUp(self) -> None:
        super().setUp()
        self.on_disk(World())
        self.hidden = False
        shown = self.world.read_back
        self.world.read_back = lambda identity: [] if self.hidden else shown(identity)  # type: ignore[method-assign]

    def swapped(self) -> dict[str, Any]:
        self.world.write({"order_id": "order-1", "amount_minor": 5_000})
        return {"refund_id": "refund-99", "order_id": "order-2"}

    def lost(self) -> Any:
        raise NO_ANSWER

    def boom(self) -> Any:
        raise ToolError("card_declined", "no")

    def test_each_step_in_a_process_of_its_own(self) -> None:
        """The steps are: an answer about another order, a call that got lost, and a good one. `False`: the
        lookup shows nothing yet."""
        for steps, count, made in (
            ((("swapped", False), ("ok", False), ("ok", False)), 1, 1),
            ((("swapped", True), ("ok", True)), 1, 1),
            ((("swapped", False), ("lost", False), ("ok", True), ("ok", True)), 2, 2),
            ((("lost", False), ("swapped", False), ("ok", True), ("ok", True)), 2, 2),
            ((("swapped", False), ("swapped", False), ("ok", False), ("ok", True)), 2, 2),
            ((("ok", True), ("ok", True), ("ok", True)), 2, 2),
        ):
            for look in (True, False):
                with self.subTest(steps=steps, look=look):
                    self.setUp()
                    self.world.requests = wanted("create_refund", {"order_id": "order-1"}, count=count)
                    if not look:
                        self.world.tool = replace(REFUND, read_back=None)
                    for i, (what, shown) in enumerate(steps):
                        self.restart()
                        self.hidden = not shown
                        self.say(self.world.chain(), f"call-{i}", {"ok": None}.get(what, getattr(self, what, None)))
                    unclear_and_lost = {"swapped", "lost"} <= {what for what, _ in steps}
                    # Without a lookup nobody can say which of two was lost, so a person decides.
                    self.assertEqual(len(self.world.ledger), made if look or not unclear_and_lost else 1)

    def test_a_correction_does_not_free_an_unclear_write(self) -> None:
        """An error, a retry that was answered about another order, and then another amount. The lookup shows
        nothing. The error was of the first try, and the slot is now that of the second one."""
        self.hidden, chain = True, self.world.chain()
        self.assertEqual(self.say(chain, "call-1", self.boom), "card_declined")
        self.assertEqual(self.say(chain, "call-2", self.swapped)["order_id"], "order-2")
        for i, amount in enumerate((4_000, 5_000, 4_000)):
            self.assertIn(self.say(chain, f"again-{i}", amount_minor=amount), ("refuse_conflict", "refuse_uncertain"))
        self.assertEqual(len(self.world.ledger), 1)

    def test_a_correction_frees_the_slot_beside_an_unclear_one(self) -> None:
        self.world.requests = wanted(
            "create_refund", *({"order_id": "order-1", "amount_minor": amount} for amount in (5_000, 3_000))
        )
        self.hidden, chain = True, self.world.chain()
        self.say(chain, "call-1", self.swapped)
        self.assertEqual(self.say(chain, "call-2", self.boom, amount_minor=3_000), "card_declined")
        self.assertEqual(self.say(chain, "call-3", amount_minor=3_000)["amount_minor"], 3_000)
        self.assertEqual(self.say(chain, "call-4"), "refuse_uncertain")
        self.assertEqual([refund["amount_minor"] for refund in self.world.ledger], [5_000, 3_000])

    def test_an_error_after_the_write_frees_nothing(self) -> None:
        def made_and_failed() -> Any:
            self.world.write({"order_id": "order-1", "amount_minor": 5_000})
            raise ToolError("card_declined", "no")

        chain = self.world.chain()
        self.assertEqual(self.say(chain, "call-1", made_and_failed), "card_declined")
        self.assertEqual(self.say(chain, "call-2", amount_minor=4_000), "refuse_conflict")
        self.assertEqual(len(self.world.ledger), 1)

    def test_after_a_restart_nobody_knows_of_the_error_and_nothing_is_freed(self) -> None:
        self.assertEqual(self.say(self.world.chain(), "call-1", self.boom), "card_declined")
        self.restart()
        self.assertEqual(self.say(self.world.chain(), "call-2", amount_minor=4_000), "refuse_conflict")
        self.assertEqual(self.say(self.world.chain(), "call-3")["amount_minor"], 5_000)

    def test_an_unclear_write_is_not_waited_for_until_the_time_limit_of_the_tool(self) -> None:
        """The tool has answered, so its effect shows within the settle time or not at all."""
        self.world.tool = replace(REFUND, timeout_ms=30_000)
        self.hidden = True
        self.say(self.world.chain(), "call-1", self.swapped)
        before = self.world.now
        self.assertEqual(self.say(self.world.chain(), "call-2"), "refuse_uncertain")
        self.assertLess(self.world.now - before, 2)

    def test_an_effect_that_shows_soon_is_found_soon(self) -> None:
        self.world.tool = replace(REFUND, timeout_ms=30_000, read_back=ReadBack(2_000))

        def late() -> Any:
            self.hidden = True
            self.world.write({"order_id": "order-1", "amount_minor": 5_000})
            self.world.later.append((self.world.now + 1, lambda: setattr(self, "hidden", False)))
            raise NO_ANSWER

        self.assertEqual(self.say(self.world.chain(), "call-1", late), "timeout")
        before = self.world.now
        self.assertEqual(self.say(self.world.chain(), "call-2")["refund_id"], "refund-1")
        self.assertLess(self.world.now - before, 2.5)

    def test_it_is_done_and_something_else_is_not(self) -> None:
        """The refund of 50 is done, and the one of 30 is still wanted. Nobody may read that all is done."""
        amounts = [{"order_id": "order-1", "amount_minor": amount} for amount in (5_000, 3_000)]
        self.world.requests = wanted("create_refund", *amounts)
        self.world.tool = replace(REFUND, redact=("currency",))  # so its answer cannot be given again
        chain = self.world.chain()
        self.say(chain, "call-1")
        for last in (False, True):
            if last:
                self.say(chain, "call-2", amount_minor=3_000)
            with self.assertRaises(WriteRefused) as refused:
                self.world.call(f"again-{last}")
            self.assertEqual(refused.exception.code, Decision.REFUSE_DONE)
            self.assertEqual("Nothing is left to do about it" in str(refused.exception), last)


    def test_a_correction_reads_again_if_the_last_read_was_a_moment_early(self) -> None:
        """Nothing was written, and the first call is long over. A store that answers a little later, as over
        the service, must not turn that into a refusal."""
        for late_ms in (5, 15, 20, 40, 200):
            with self.subTest(late_ms=late_ms):
                self.setUp()
                store, world, claims = self.world.store, self.world, []

                class Slow:
                    def __getattr__(self, name: str, late_ms: int = late_ms, claims: list[int] = claims) -> Any:
                        def ask(*args: Any, **more: Any) -> Any:
                            answer = getattr(store, name)(*args, **more)
                            if name == "claim":
                                claims.append(1)
                                world.now += 0.005 if len(claims) < 3 else late_ms / 1000
                            return answer

                        return ask

                world.store = Slow()
                chain = world.chain()
                self.assertEqual(self.say(chain, "call-1", self.boom), "card_declined")
                self.assertEqual(self.say(chain, "call-2", amount_minor=4_000)["amount_minor"], 4_000)
                self.assertEqual(len(world.ledger), 1)


class ReceiptTest(unittest.TestCase):
    """The receipt of a write and the Shield hear the same answer, and must not disagree about it."""

    def test_an_answer_about_another_order_is_no_receipt(self) -> None:
        answers: tuple[tuple[Any, bool], ...] = (
            ("order-1", True), (" order-1 ", True), (None, True), ("order-2", False), ("ORDER-1", False), (1, False), (2**60, False),
        )  # fmt: skip
        for shown, proven in answers:
            with self.subTest(shown=shown), tempfile.TemporaryDirectory() as folder:
                store = SqliteActionStore(Path(folder, "claims.db"))
                self.addCleanup(store.close)
                armor = Armor("agent", "1", events=MemoryEvents(), actions=store, mode="guard", store_timeout=30)

                def create_refund(order_id: str, shown: Any = shown) -> dict[str, Any]:
                    return {"refund_id": "refund-1", "order_id": shown}

                tool = armor.tool(
                    create_refund, side_effect="write", identity_fields="order_id", effect_id_field="refund_id", timeout_ms=10
                )
                with armor.run(task_id="ticket-1") as run:
                    tool("order-1")
                (receipt,) = action_receipts(armor.read(run.id))
                (slot,) = store.find("local", "default", receipt.action.key)
                self.assertEqual(receipt.state, slot.state)
                self.assertEqual(receipt.state, ActionState.DONE if proven else ActionState.UNCERTAIN)
                self.assertEqual(receipt.effect_id, "refund-1" if proven else None)


class AdviceTest(Case):
    """Whoever follows the advice must not get two refunds."""

    UNKNOWN = (
        *(code for code, meaning in FAULT_ERRORS.items() if meaning is ErrorMeaning.UNKNOWN),
        "ConnectionResetError", "ReadTimeout", "ETIMEDOUT", "ECONNRESET", "socket_closed", "RuntimeError", "Exception",
        "internal_error", "HTTP_502", "ServiceUnavailable", "request_aborted", "BrokenPipeError", "OSError",
        "ReadError", "WriteError", "OperationalError",
    )  # fmt: skip

    def after(self, code: str) -> tuple[list[str], str]:
        """What the log says, and what the agent reads when it then sends another amount."""
        logging.disable(logging.NOTSET)
        self.world = World()
        self.world.tool = replace(REFUND, read_back=None)

        def fails() -> Any:
            raise ToolError(code, "it did not work")

        chain = self.world.chain()
        with self.assertLogs("plotarmor.shield", logging.WARNING) as logs:
            logging.getLogger("plotarmor.shield").warning("so that there is one")
            for i in range(2):
                self.say(chain, f"call-{i}", fails, task=f"ticket-{i}")
        with self.assertRaises(WriteRefused) as refused:
            chain.call(self.world.invocation("call-3", {"amount_minor": 4_000}, "ticket-0"))
        return [line for line in logs.output if "errors=" in line], str(refused.exception)

    def test_says_nothing_about_an_error_whose_name_shows_that_nobody_can_know(self) -> None:
        for code in self.UNKNOWN:
            with self.subTest(code):
                said, refusal = self.after(code)
                self.assertEqual(said, [])
                self.assertNotIn("no_effect", refusal)

    def test_names_the_condition_and_what_happens_without_it(self) -> None:
        said, refusal = self.after("invalid_amount")
        self.assertEqual(len(said), 1)  # once for a run, and not for each call
        for text in (said[0], refusal):
            self.assertIn('errors={"invalid_amount": "no_effect"}', text)
            self.assertIn("If the target system guarantees that nothing was written", text)
            self.assertIn("the write could be made twice", text)

    def test_the_log_says_nothing_about_a_fault_that_a_test_made(self) -> None:
        said, refusal = self.after("rate_limit")
        self.assertEqual(said, [])
        self.assertIn('errors={"rate_limit": "no_effect"}', refusal)

    def test_a_code_that_may_hold_data_is_not_repeated(self) -> None:
        for code in ("no refund for ana@example.com", "x" * 61, ""):
            self.assertFalse(may_be_declared(REFUND, code))


class TotalTest(Case):
    def setUp(self) -> None:
        super().setUp()
        self.phones = Phones()
        self.on_disk(self.phones)

    def test_an_unchanged_total_does_not_settle_an_answer_about_another_phone(self) -> None:
        for moved in (False, True):
            with self.subTest(moved=moved):
                self.setUp()

                def other(moved: bool = moved) -> dict[str, Any]:
                    self.phones.calls += 1
                    if moved:
                        self.phones.moves.append(("P-1", 10, self.phones.now))
                    return {"status": "ok", "phone": "P-2"}

                self.say(self.world.chain(), "call-1", other)
                self.world.now += 100
                self.assertEqual(self.say(self.world.chain(), "call-2"), "refuse_done" if moved else "refuse_uncertain")
                self.assertEqual(self.phones.calls, 1)
                slot = self.phones.slots()[0]
                self.assertEqual(slot.confirmed_by, ConfirmedBy.TOTAL if moved else None)

    def test_a_total_is_compared_only_for_the_slot_that_the_claim_is_about(self) -> None:
        """The first top-up was made, and somebody took the same amount off. The total looks untouched. The
        claim is about the second slot, and names only what moved the total since that one began."""
        self.phones.requests = wanted("top_up", {"phone": "P-1", "amount": 10}, {"phone": "P-1", "amount": 30})
        chain = self.world.chain()

        def fails(amount: int) -> Callable[[], Any]:
            def run() -> Any:
                self.phones.calls += 1
                if amount:
                    self.phones.moves.append(("P-1", amount, self.phones.now))
                raise ToolError("invalid", "no")

            return run

        self.assertEqual(self.say(chain, "call-1", fails(50), amount=50), "invalid")  # made, whatever it says
        self.world.now += 10
        charge = replace(TOP_UP, name="charge", total=Total("credit", 200, OtherWriters.NONE, -1, "amount"))
        with mock.patch.object(self.phones, "tool", charge):
            self.assertEqual(self.say(self.world.chain(), "call-2", amount=50, task="ticket-2"), {"status": "ok"})
        self.world.now += 10
        self.assertEqual(self.say(chain, "call-3", fails(0), amount=10), "invalid")
        self.world.now += 10
        self.assertEqual(self.say(chain, "call-4", amount=30), {"status": "ok"})  # in the slot of the 10
        self.assertIsNot(self.phones.slots()[0].state, ActionState.FAILED)
        self.assertEqual(self.say(chain, "call-5", amount=10), "refuse_conflict")
        self.assertEqual([amount for _, amount, _ in self.phones.moves], [50, -50, 30])


class JobTest(Case):
    def setUp(self) -> None:
        super().setUp()
        self.warehouse = Warehouse()
        self.on_disk(self.warehouse)

    def test_a_result_about_another_order_does_not_finish_ours(self) -> None:
        """And what the system says about that job later is not about ours either."""
        said = JobStatus(JobState.SUCCEEDED, "P-7", {"job": "J-1", "state": "queued", "order": "O-2"})
        self.warehouse.job_status = lambda _: said
        self.say(self.world.chain(), "call-1")
        for i, later in enumerate((said, JobState.FAILED, JobState.SUCCEEDED)):
            self.warehouse.job_status = lambda _, later=later: later
            self.assertEqual(self.say(self.world.chain(), f"again-{i}"), "refuse_uncertain")
            self.world.now += 100
        self.assertEqual(self.warehouse.calls, 1)
        self.assertTrue(self.warehouse.slots()[0].attempt.never_settles)
        self.warehouse.ends("J-1")  # the parcel for our order is there now
        self.assertEqual(self.say(self.world.chain(), "call-9"), {"job": "J-1", "state": "queued"})
        slot = self.warehouse.slots()[0]
        self.assertEqual((slot.state, slot.effect_id), (ActionState.DONE, "P-1"))

    def test_a_correction_waits_no_longer_than_the_owner_allows(self) -> None:
        job = Job("job", timeout_ms=600_000, wait_ms=1_000)
        self.warehouse.tool = replace(self.warehouse.tool, job=job)

        def boom() -> Any:
            raise ToolError("too_many", "no")

        chain = self.world.chain()
        self.assertEqual(self.say(chain, "call-1", boom), "too_many")
        before = self.world.now
        with mock.patch("plotarmor.chain.time.sleep", self.world.sleep), self.assertRaises(WriteRefused) as refused:
            chain.call(self.world.invocation("call-2", {"boxes": 3}, "ticket-1"))
        self.assertLess(self.world.now - before, 1.5)
        self.assertEqual(refused.exception.code, Decision.REFUSE_CONFLICT)
        self.assertRegex(str(refused.exception), r"Call again in 11 minutes: then PlotArmor looks once more, and lets this one")
        self.world.now += 11 * 60
        self.assertEqual(self.say(chain, "call-3", boxes=3), {"job": "J-1", "state": "queued"})
        self.assertEqual(self.warehouse.calls, 1)

    def test_a_job_that_was_accepted_for_another_order(self) -> None:
        self.warehouse.tool = replace(self.warehouse.tool, read_back=None)
        other = {"job": "J-9", "state": "queued", "order": "O-2"}
        self.assertEqual(self.say(self.world.chain(), "call-1", lambda: other), other)
        self.world.now += 1_000
        self.assertEqual(self.say(self.world.chain(), "call-2"), "refuse_uncertain")
        self.assertEqual((self.warehouse.calls, self.warehouse.asked), (0, []))


if __name__ == "__main__":
    unittest.main()
