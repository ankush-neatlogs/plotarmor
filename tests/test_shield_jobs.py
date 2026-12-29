"""IDEM-020: a tool that only starts a job, such as a warehouse that packs a parcel when it gets to it."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.interfaces import FoundEffect, Invocation, JobState, JobStatus, Tool, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import (
    ActionState,
    AgentVersion,
    ConfirmedBy,
    ContractError,
    Decision,
    ErrorMeaning,
    ExternalAction,
    Job,
    Mode,
    OnFailure,
    Plane,
    ReadBack,
    Request,
    RunContext,
    SideEffectKind,
    ToolDef,
)
from plotarmor.shield import SqliteActionStore, settle, write_name
from tests.test_shield import World

PACK = ToolDef(
    name="pack",
    version="1",
    input_schema={"type": "object", "properties": {"order": {}, "boxes": {}, "note": {}}},
    output_schema={"type": "object", "properties": {"state": {"const": "queued"}}, "required": ["job", "state"]},
    side_effect=SideEffectKind.WRITE,
    timeout_ms=1_000,
    identity_fields=("order",),
    content_fields=("boxes",),
    read_back=ReadBack(200),
    errors={"closed": ErrorMeaning.NO_EFFECT},
    job=Job("job", timeout_ms=60_000),
)
RUN, REPLAY, CONFLICT = Decision.RUN, Decision.REPLAY, Decision.REFUSE_CONFLICT
UNCERTAIN, DONE = Decision.REFUSE_UNCERTAIN, Decision.REFUSE_DONE


class Warehouse(World):
    """A job is at work until the test ends it."""

    def __init__(self) -> None:
        super().__init__()
        self.tool = PACK
        self.jobs: dict[str, tuple[JobState, dict[str, Any]]] = {}
        self.asked: list[str] = []
        self.answers: list[str] = []  # "lost": no job, no answer. "late": a job, and no answer
        self.job_status: Any = self.status

    def pack(self, order: str, boxes: int) -> dict[str, Any]:
        self.calls += 1
        self.now += 0.01
        how = self.answers.pop(0) if self.answers else "ok"
        job = f"J-{len(self.jobs) + 1}"
        if how != "lost":
            self.jobs[job] = JobState.RUNNING, {"order": order, "boxes": boxes, "parcel": f"P-{job[2:]}"}
        if how != "ok":
            raise ToolTimeout("no response")
        return {"job": job, "state": "queued"}

    def ends(self, job: str, state: JobState = JobState.SUCCEEDED) -> None:
        self.jobs[job] = state, self.jobs[job][1]
        if state is JobState.SUCCEEDED:
            self.ledger.append(self.jobs[job][1])

    def status(self, job: str) -> Any:
        self.asked.append(job)
        return self.jobs[job][0].value

    def read_back(self, identity: Any) -> list[FoundEffect]:
        self.reads += 1
        if self.unreadable:
            raise OSError("no connection")
        return [FoundEffect(p["parcel"], p) for p in self.ledger if p["order"] == identity["order"]]

    def invocation(self, call_id: str, arguments: dict[str, Any], task: str, execute: Any = None) -> Invocation:
        given = {"order": "O-1", "boxes": 2} | arguments
        context = RunContext(
            "org-1", "project-1", f"run-of-{call_id}", AgentVersion("agent", "1"), Plane.BUILD, self.mode,
            task_id=task, requests=self.requests,
        )  # fmt: skip
        reads = self.read_back if self.tool.read_back else None
        tool = Tool(self.tool, self.pack, reads, job_status=self.job_status)
        return Invocation(context, tool, call_id, given, execute or (lambda: self.pack(given["order"], given["boxes"])))

    def slots(self, task: str = "ticket-1") -> Any:
        action = ExternalAction("org-1", "project-1", f"task:{task}", "pack", {"order": "O-1"}, {})
        return self.store.find("org-1", "project-1", action.key)


class JobTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = Warehouse()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def fails(self, *args: Any, **arguments: Any) -> None:
        with self.assertRaises(ToolTimeout):
            self.world.call(*args, **arguments)

    def refused(self, decision: Decision, *args: Any, **arguments: Any) -> str:
        calls = self.world.calls
        with self.assertRaises(WriteRefused) as caught:
            self.world.call(*args, **arguments)
        self.assertEqual((caught.exception.code, self.world.calls), (decision.value, calls))
        return str(caught.exception)

    def test_a_repeat_while_the_job_is_at_work_gets_the_same_answer(self) -> None:
        first = self.world.call()
        self.assertEqual(self.world.call("call-2"), first)
        self.assertEqual((self.world.calls, self.world.asked), (1, ["J-1"]))
        self.assertIs(self.world.slots()[0].state, ActionState.ACCEPTED)
        self.assertEqual(self.world.last.decision, REPLAY)
        self.assertIn("has started a job", self.world.last.reason)
        self.assertLess(self.world.now, 1)

    def test_a_job_that_failed_is_started_again(self) -> None:
        self.world.call()
        self.world.ends("J-1", JobState.FAILED)
        self.assertEqual(self.world.call("call-2")["job"], "J-2")
        self.assertEqual(self.world.last.decision, RUN)
        self.assertLess(self.world.now, 1)  # its own word is enough, so nobody waits
        self.world.ends("J-2", JobState.FAILED)
        # Nothing was packed, so another number of boxes is no conflict.
        self.assertEqual(self.world.call("call-3", boxes=3)["job"], "J-3")
        slot = self.world.slots()[0]
        self.assertEqual((slot.slot, slot.attempt_number, slot.job.job_id), (1, 3, "J-3"))

    def test_a_job_that_succeeded_is_done(self) -> None:
        first = self.world.call()
        self.world.ends("J-1")
        self.assertEqual(self.world.call("call-2"), first)
        slot = self.world.slots()[0]
        self.assertEqual((slot.state, slot.confirmed_by), (ActionState.DONE, ConfirmedBy.JOB))
        self.assertIsNone(slot.effect_id)  # the status names no parcel, and nobody guesses one
        self.assertEqual(self.world.call("call-3"), first)
        self.assertEqual(self.world.asked, ["J-1"])
        message = self.refused(CONFLICT, "call-4", boxes=5)
        self.assertIn("pack for order O-1 is already done: ", message)

    def test_a_status_can_give_the_result(self) -> None:
        self.world.call()
        parcel = {"job": "J-1", "state": "queued", "parcel": "P-9", "weight": 3}
        self.world.job_status = lambda _: JobStatus(JobState.SUCCEEDED, "P-9", parcel)
        self.assertEqual(self.world.call("call-2"), parcel)
        slot = self.world.slots()[0]
        self.assertEqual((slot.state, slot.confirmed_by, slot.effect_id), (ActionState.DONE, ConfirmedBy.JOB, "P-9"))
        self.assertEqual(self.world.call("call-3"), parcel)
        self.assertEqual(self.world.calls, 1)

    def test_what_the_system_does_not_know_proves_nothing(self) -> None:
        """The read-back decides, and "not there" counts only when the job must be over."""

        def lost(_: str) -> Any:
            raise OSError("no connection")

        for status in (lambda _: "unknown", lambda _: JobState.UNKNOWN, lambda _: "lunch", lambda _: None, lost, None):
            self.setUp()
            self.world.job_status = status
            first = self.world.call()
            self.world.later.append((20.0, lambda: self.world.ends("J-1")))
            self.assertEqual(self.world.call("call-2"), first)
            self.assertTrue(20 < self.world.now < 60, self.world.now)
            self.assertEqual(self.world.calls, 1)

            self.setUp()
            self.world.job_status = status
            self.world.call()
            self.assertEqual(self.world.call("call-2")["job"], "J-2")
            self.assertGreater(self.world.now, 60)

    def test_the_answer_got_lost(self) -> None:
        """Nobody knows the id of the job, so only the parcel can tell."""
        self.world.answers = ["late"]
        self.fails()
        self.world.later.append((30.0, lambda: self.world.ends("J-1")))
        message = self.refused(DONE, "call-2")
        self.assertIn("pack for order O-1 is already done: ", message)
        self.assertEqual((self.world.calls, self.world.asked), (1, []))

        self.setUp()
        self.world.answers = ["lost"]
        self.fails()
        self.assertEqual(self.world.call("call-2")["job"], "J-1")
        self.assertGreater(self.world.now, 61)

    def test_a_repeat_need_not_wait_until_the_job_must_be_over(self) -> None:
        self.world.tool = replace(PACK, job=Job("job", 60_000, wait_ms=2_000))
        self.world.answers = ["lost"]
        self.fails()
        message = self.refused(UNCERTAIN, "call-2")
        self.assertTrue(2 <= self.world.now < 3, self.world.now)
        self.assertIn("Nobody knows yet whether pack for order O-1 is done", message)
        self.assertIn("Call it again with the same values in 62 seconds", message)
        self.assertIn("Nothing is done twice", message)
        self.world.now += 62
        self.assertEqual(self.world.call("call-3")["job"], "J-1")

    def test_a_running_call_is_not_waited_for_longer_either(self) -> None:
        self.world.tool = replace(PACK, job=Job("job", 60_000, wait_ms=2_000))
        with mock.patch.object(self.world, "pack", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            with mock.patch.object(type(self.world.store), "finish", side_effect=OSError):
                self.world.call()  # the process dies: the slot stays claimed
        self.refused(UNCERTAIN, "call-2")
        self.assertTrue(2 <= self.world.now < 4, self.world.now)
        self.world.now += 63
        self.assertEqual(self.world.call("call-3")["job"], "J-1")

    def test_when_nothing_can_tell_a_person_decides(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = self.world.store = SqliteActionStore(Path(folder, "claims.db"))
            self.addCleanup(store.close)
            self.world.tool, self.world.job_status = replace(PACK, read_back=None), None
            self.world.tool = replace(self.world.tool, job=Job("job", 1), timeout_ms=1)
            with mock.patch("plotarmor.shield.sqlite._steady_ms", lambda: int(self.world.now * 1000)):
                self.world.call()
                self.world.now += 10
                self.assertEqual(store.in_doubt(), [])  # nobody has a reason to doubt a job that was accepted
                message = self.refused(UNCERTAIN, "call-2")
                [(record, _)] = store.in_doubt()
                self.assertIn(f"The write is {write_name(record)}", message)
                self.assertNotIn("Call it again", message)
                settle(
                    store, "org-1", "project-1", record.action_key, 1, happened=True, person="Ana", reason="I looked",
                )  # fmt: skip
                # Ana may have packed it by hand, so the answer that accepted the job is not about it.
                self.assertIn("is already done", self.refused(DONE, "call-3"))
                self.assertEqual(self.world.calls, 1)

    def test_two_are_wanted_and_one_of_them_failed(self) -> None:
        """The first job is at work. A third call must not be told so: it is for the one that failed."""
        self.world.requests = (Request("r", "ticket", "pack", {"order": "O-1"}, 2),)
        for failed, other in (("J-2", "J-1"), ("J-1", "J-2")):
            requests = self.world.requests
            self.setUp()
            self.world.requests = requests
            self.world.call()
            self.world.call("call-2")
            self.world.ends(failed, JobState.FAILED)
            self.assertEqual(self.world.call("call-3")["job"], "J-3")
            self.assertIn(self.world.call("call-4")["job"], (other, "J-3"))
            self.assertEqual(self.world.calls, 3)

    def test_one_job_is_not_two_writes(self) -> None:
        """Two are wanted, and the system answers both calls with the same job. Only one parcel is packed, so
        nobody may say that both are done."""
        self.world.requests = (Request("r", "ticket", "pack", {"order": "O-1"}, 2),)
        first = self.world.call()
        with mock.patch.object(self.world, "pack", return_value=first):
            self.assertEqual(self.world.call("call-2"), first)
        self.world.ends("J-1")
        self.world.now = 100
        self.refused(UNCERTAIN, "call-3")
        self.assertEqual([slot.state for slot in self.world.slots()], [ActionState.UNCERTAIN] * 2)

    def test_two_are_wanted_and_the_answer_to_one_got_lost(self) -> None:
        self.world.requests = (Request("r", "ticket", "pack", {"order": "O-1"}, 2),)
        self.world.answers = ["ok", "lost"]
        self.world.call()
        self.fails("call-2")
        self.assertEqual(self.world.call("call-3")["job"], "J-2")
        self.assertEqual(self.world.calls, 3)

    def test_other_content_while_the_job_is_at_work(self) -> None:
        self.world.call()
        message = self.refused(CONFLICT, "call-2", boxes=3)
        self.assertIn("pack for order O-1 is under way: an earlier call has started it", message)
        self.assertIn("because it has another boxes", message)
        self.assertNotIn("plotarmor settle", message)

    def test_an_answer_that_may_not_be_stored_is_not_given_again(self) -> None:
        self.world.tool = replace(PACK, redact=("job",))
        self.world.call()
        message = self.refused(UNCERTAIN, "call-2")
        self.assertIn("is under way", message)
        self.assertIn("because it would do the same again", message)
        self.assertNotIn("J-1", message + self.world.last.reason)

    def test_an_answer_that_is_no_acceptance(self) -> None:
        """So nobody knows whether a job was started. Only a read can tell, when it must be over."""
        for answer in ({"job": "J-7", "state": "rejected"}, {"state": "queued", "job": None}, "queued"):
            self.setUp()
            with mock.patch.object(self.world, "pack", return_value=answer):
                self.world.call()
            self.assertIs(self.world.slots()[0].state, ActionState.UNCERTAIN)
            self.assertEqual(self.world.call("call-2")["job"], "J-1")
            self.assertGreater(self.world.now, 60)

    def test_the_store_fails_when_a_job_has_ended(self) -> None:
        """Then nothing may run, also if the owner would let a write through that nothing is known about."""
        for state in (JobState.SUCCEEDED, JobState.FAILED):
            self.setUp()
            self.world.tool = replace(PACK, on_shield_failure=OnFailure.ALLOW)
            self.world.call()
            self.world.ends("J-1", state)
            with mock.patch.object(type(self.world.store), "finish", side_effect=OSError("disk full")):
                self.refused(Decision.SHIELD_FAILED, "call-2")
            self.assertEqual(self.world.call("call-3")["job"], "J-1" if state is JobState.SUCCEEDED else "J-2")

    def test_observe_mode_asks_nothing(self) -> None:
        self.world.mode = Mode.OBSERVE
        self.world.call()
        self.world.call("call-2")
        self.assertEqual((self.world.calls, self.world.asked, self.world.reads), (2, [], 0))
        self.assertEqual([d.decision for d in self.world.log.decisions], [RUN, UNCERTAIN])

    def test_refuses_a_declaration_that_makes_no_sense(self) -> None:
        with self.assertRaisesRegex(ContractError, "needs identity_fields"):
            replace(PACK, identity_fields=(), content_fields=(), read_back=None)
        with self.assertRaisesRegex(ValueError, "job_status needs job"):
            Tool(replace(PACK, job=None, read_back=None), print, job_status=print)


class JobEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = Warehouse()

    def test_a_success_with_a_malformed_result_does_not_confirm_the_write(self) -> None:
        w = self.world
        w.tool = replace(PACK, read_back=None)
        first = w.call()
        w.job_status = lambda _: JobStatus(JobState.SUCCEEDED, "P-9", {"invalid": True})
        with self.assertRaises(WriteRefused):
            w.call("malformed")
        self.assertEqual((w.last.decision, w.calls), (UNCERTAIN, 1))
        slot = w.slots()[0]
        self.assertIs(slot.state, ActionState.UNCERTAIN)
        self.assertIsNone(slot.result)
        self.assertIsNone(slot.effect_id)
        w.job_status = lambda _: JobState.SUCCEEDED
        self.assertEqual(w.call("later"), first)
        self.assertEqual(w.calls, 1)

    def test_a_status_that_names_another_effect_than_its_result_proves_nothing(self) -> None:
        w = self.world
        w.tool = replace(PACK, read_back=None, effect_id_field="parcel")
        first = w.call()
        w.job_status = lambda _: JobStatus(JobState.SUCCEEDED, "P-9", first | {"parcel": "P-8"})
        with self.assertRaises(WriteRefused):
            w.call("contradicts itself")
        slot = w.slots()[0]
        self.assertEqual((slot.state, slot.effect_id, slot.result), (ActionState.UNCERTAIN, None, None))
        w.job_status = lambda _: JobStatus(JobState.SUCCEEDED, "P-9", first | {"parcel": "P-9"})
        self.assertEqual(w.call("later")["parcel"], "P-9")
        self.assertEqual((w.slots()[0].effect_id, w.calls), ("P-9", 1))

    def test_the_result_of_another_job_proves_nothing(self) -> None:
        w = self.world
        w.tool = replace(PACK, read_back=None)
        first = w.call()
        w.job_status = lambda _: JobStatus(JobState.SUCCEEDED, "P-9", first | {"job": "J-2"})
        with self.assertRaises(WriteRefused):
            w.call("about J-2")
        slot = w.slots()[0]
        self.assertEqual((slot.state, slot.effect_id, slot.result), (ActionState.UNCERTAIN, None, None))
        w.job_status = lambda _: JobStatus(JobState.SUCCEEDED, "P-9", {"state": "queued"} | first)
        self.assertEqual((w.call("later"), w.calls), (first, 1))

    def test_a_job_id_reused_for_another_order_cannot_free_the_first_slot(self) -> None:
        w = self.world
        first = w.call()
        w.ends("J-1")
        w.jobs.clear()
        w.call("b", "B", order="O-2")
        w.ends("J-1", JobState.FAILED)
        self.assertEqual(w.call("r"), first)
        self.assertEqual(w.calls, 2)
        self.assertIs(w.slots()[0].confirmed_by, ConfirmedBy.READ_BACK)

    def test_an_id_reused_during_a_status_call_invalidates_the_answer(self) -> None:
        w = self.world
        w.call()
        w.ends("J-1")

        def reused(job: str) -> str:
            w.jobs.clear()
            w.call("b", "B", order="O-2")
            w.ends(job, JobState.FAILED)
            return "failed"

        w.job_status = reused
        w.call("r")
        self.assertEqual(w.calls, 2)
        self.assertIs(w.slots()[0].confirmed_by, ConfirmedBy.READ_BACK)

    def test_a_crash_after_a_delayed_claim_cannot_move_the_read_past_a_job(self) -> None:
        w = self.world
        w.call()
        w.now = 60
        claim = w.store.claim

        def delayed(*args: Any) -> None:
            w.ends("J-1")
            w.now += 4.5
            claim(*args)
            raise KeyboardInterrupt

        with mock.patch.object(w.store, "claim", delayed), self.assertRaises(KeyboardInterrupt):
            w.call("b", "B")
        self.assertEqual(w.calls, 1)
        w.now = 200
        with self.assertRaises(WriteRefused):
            w.call("r", "B")
        self.assertEqual((w.last.decision, w.calls), (UNCERTAIN, 1))
        self.assertIsNone(w.slots("B")[0].effect_id)

    def test_a_job_cannot_take_the_parcel_of_a_later_job_with_a_lost_answer(self) -> None:
        w = self.world
        w.call()
        w.ends("J-1", JobState.FAILED)
        w.now, w.answers = 70, ["late"]
        with self.assertRaises(ToolTimeout):
            w.call("b", "B")
        w.ends("J-2")
        w.now, w.job_status = 140, None
        with self.assertRaises(WriteRefused):
            w.call("r")
        self.assertIs(w.last.decision, UNCERTAIN)
        self.assertIsNone(w.slots()[0].effect_id)
        with self.assertRaises(WriteRefused):
            w.call("s", "B")
        self.assertEqual((w.last.decision, w.calls), (DONE, 2))
        self.assertEqual(w.slots("B")[0].effect_id, "P-2")

    def test_a_status_can_finish_another_parcel_after_the_read(self) -> None:
        w = self.world
        w.call()
        w.ends("J-1")
        w.call("b", "B")

        def finish(job: str) -> str:
            w.ends(job)
            return "succeeded"

        w.job_status = finish
        with self.assertRaises(WriteRefused) as refused:
            w.call("c", "B", boxes=3)
        self.assertNotIn("Nothing else was sent", str(refused.exception))
        self.assertIn("2 records", str(refused.exception))
        self.assertEqual(w.last.found_effect_ids, ("P-1", "P-2"))

    def test_a_hidden_acceptance_can_be_checked_again(self) -> None:
        w = self.world
        w.tool = replace(PACK, redact=("job",))
        w.call()
        with self.assertRaises(WriteRefused) as refused:
            w.call("repeat")
        self.assertIn("Call it again with the same values", str(refused.exception))
        self.assertNotIn("Do not try again.", str(refused.exception))
        w.ends("J-1", JobState.FAILED)
        self.assertEqual(w.call("after")["job"], "J-2")

    def test_who_does_not_want_to_wait_still_asks(self) -> None:
        w = self.world
        w.tool = replace(PACK, job=Job("job", 60_000, wait_ms=0))
        first, before = w.call(), w.now
        self.assertEqual(w.call("while-at-work"), first)
        w.ends("J-1", JobState.UNKNOWN)
        with self.assertRaisesRegex(WriteRefused, "Call it again with the same values in 6[0-9] seconds"):
            w.call("nobody-knows")
        w.ends("J-1", JobState.FAILED)
        self.assertEqual(w.call("failed")["job"], "J-2")
        self.assertLess(w.now - before, 1)
        self.assertEqual((w.calls, w.asked), (2, ["J-1"] * 3))

    def test_a_status_with_a_deadline_has_the_callers_context(self) -> None:
        w = self.world
        w.tool = replace(PACK, job=Job("job", 60_000, wait_ms=10_000))
        account = contextvars.ContextVar[str]("account")
        token = account.set("warehouse-1")
        self.addCleanup(account.reset, token)
        w.call()
        w.ends("J-1", JobState.FAILED)
        w.job_status = lambda job: w.status(job) if account.get() == "warehouse-1" else "unknown"
        self.assertEqual(w.call("r")["job"], "J-2")
        self.assertEqual(w.asked, ["J-1"])

    def test_the_wait_limit_includes_a_blocked_status_call(self) -> None:
        w = self.world
        w.tool = replace(PACK, job=Job("job", 60_000, wait_ms=100))
        w.call()
        release, finished = threading.Event(), threading.Event()

        def blocked(job: str) -> str:
            release.wait(3)
            finished.set()
            return "failed"

        w.job_status = blocked
        try:
            with self.assertRaises(WriteRefused):
                w.call("r")
            self.assertFalse(finished.is_set())
            self.assertEqual((w.calls, w.last.decision), (1, UNCERTAIN))
        finally:
            release.set()
            self.assertTrue(finished.wait(3))

    def test_the_wait_limit_includes_an_async_status_call(self) -> None:
        w = self.world
        w.tool = replace(PACK, job=Job("job", 60_000, wait_ms=100))
        w.call()

        async def blocked(job: str) -> str:
            await asyncio.sleep(3)
            return "failed"

        w.job_status = blocked
        with self.assertRaises(WriteRefused):
            asyncio.run(w.acall("r", None))
        self.assertEqual((w.calls, w.last.decision), (1, UNCERTAIN))


class SqliteJobEvidenceTest(JobEvidenceTest):
    def setUp(self) -> None:
        super().setUp()
        self.world.use_sqlite(self)


class WrapperTest(unittest.TestCase):
    def test_a_job_can_be_declared_where_the_tool_is_wrapped(self) -> None:
        jobs: dict[str, str] = {}
        with tempfile.TemporaryDirectory() as folder:
            armor = Armor("clerk", "1", events=Path(folder, "e.db"), actions=Path(folder, "c.db"), mode="guard", plane="build")

            @armor.tool(
                side_effect="write", identity_fields="shelf", timeout_ms=1_000,
                job=Job("job_id", timeout_ms=60_000), job_status=jobs.__getitem__,
            )  # fmt: skip
            def count_shelf(shelf: str) -> dict[str, Any]:
                jobs[str(len(jobs) + 1)] = "running"
                return {"job_id": len(jobs)}

            with armor.run(task_id="ticket-1"):
                self.assertEqual([count_shelf("S-1"), count_shelf("S-1")], [{"job_id": 1}] * 2)
                jobs["1"] = "failed"
                self.assertEqual(count_shelf("S-1"), {"job_id": 2})
        self.assertEqual(jobs, {"1": "failed", "2": "running"})


if __name__ == "__main__":
    unittest.main()
