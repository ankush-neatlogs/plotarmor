"""The Postgres action store: the conformance tests, and many processes at once."""

from __future__ import annotations

import multiprocessing
import threading
import unittest
from collections import Counter
from typing import Any

import psycopg

from plotarmor.interfaces import ActionStore
from plotarmor.schema import AcceptedJob, ActionState, ClaimOutcome, ConfirmedBy, Payload
from plotarmor.storage import Database, PostgresActionStore, StorageError
from tests.action_store import NOW, ActionStoreConformance, action, attempt, run_threads
from tests.postgres_support import PostgresCase

ORDERS, PROCESSES = 12, 6


class PostgresActionStoreTest(ActionStoreConformance, PostgresCase):
    def setUp(self) -> None:
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("TRUNCATE plotarmor.action_slots")
        self.pool = self.database()
        super().setUp()

    def open(self) -> ActionStore:
        return PostgresActionStore(self.pool)

    def test_many_processes_get_as_many_slots_as_allowed_and_one_effect(self) -> None:
        """Each process claims every order and says that its write made the same effect."""
        spawn = multiprocessing.get_context("spawn")
        with spawn.Pool(PROCESSES) as pool:
            answers = pool.starmap(_work, [(self.service_url, number) for number in range(PROCESSES)])
        for order in range(ORDERS):
            outcomes = Counter(answer[order][0] for answer in answers)
            self.assertEqual(outcomes[ClaimOutcome.RUN.value], 2, outcomes)
            self.assertEqual(sum(outcomes.values()) - outcomes[ClaimOutcome.RUN.value], outcomes["wait"])
            self.assertEqual(sorted(answer[order][1] for answer in answers), [False] * 5 + [True])
            slots = self.slots(_order(order))
            self.assertEqual([slot.slot for slot in slots], [1, 2])
            self.assertEqual(Counter(slot.state for slot in slots), {ActionState.DONE: 1, ActionState.CLAIMED: 1})

    def test_two_tries_that_get_one_job_id_at_once_are_both_marked(self) -> None:
        """They are about different orders, so they do not wait for each other's target. And both kinds of
        call at once: ends with the job, and other ends of the same slots."""
        for round_ in range(8):
            job = AcceptedJob(f"job-{round_}", Payload.of(None))
            records = [self.claim(action(f"order-{round_}-{i}")).record for i in range(6)]
            ended, gate = [], threading.Barrier(len(records))

            def end(i: int, records: Any = records, job: Any = job, ended: Any = ended, gate: Any = gate) -> None:
                gate.wait()
                ended.append(self.store.finish(records[i], ActionState.ACCEPTED, NOW, job=job))
                self.store.claim(action(f"order-{round_}-{i}"), attempt("call-2"), NOW)

            run_threads(end, len(records))
            self.assertEqual(ended, [True] * len(records))
            slots = [self.slots(action(f"order-{round_}-{i}"))[0] for i in range(len(records))]
            self.assertEqual([slot.job.shared for slot in slots], [True] * len(records))

    def test_the_caller_has_no_say_in_whether_a_job_is_shared(self) -> None:
        told = AcceptedJob("job-1", Payload.of(None), shared=True)
        self.assertTrue(self.store.finish(self.claim(action()).record, ActionState.ACCEPTED, NOW, job=told))
        self.assertFalse(self.slots(action())[0].job.shared)

    def test_an_ingest_finish_keeps_a_shared_accepted_job(self) -> None:
        job = AcceptedJob("job-1", Payload.of(None))
        first = self.claim(action()).record
        second = self.claim(action("order-2")).record
        self.assertTrue(self.store.finish(first, ActionState.ACCEPTED, NOW, job=job))
        self.assertTrue(self.store.finish(second, ActionState.ACCEPTED, NOW, job=job))
        accepted = self.slots(action())[0]
        self.assertTrue(accepted.job.shared)

        ended = AcceptedJob("job-2", Payload.of(None))
        self.assertTrue(
            self.store.finish(
                accepted,
                ActionState.DONE,
                NOW,
                effect_id="refund-1",
                result=Payload.of({"ok": True}),
                confirmed_by=ConfirmedBy.RESPONSE,
                job=ended,
            )
        )
        stored = self.slots(action())[0]
        self.assertEqual((stored.job.job_id, stored.job.shared), ("job-1", True))
        self.assertEqual((stored.effect_id, stored.result), ("refund-1", Payload.of({"ok": True})))

    def test_a_record_that_cannot_be_read_stops_the_store(self) -> None:
        self.claim(action())
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("UPDATE plotarmor.action_slots SET record = '{}'")
        with self.assertRaisesRegex(StorageError, "damaged: a record cannot be read"):
            self.claim(action(), attempt("call-2"))

    def test_a_database_that_is_gone_raises_and_says_so(self) -> None:
        with self.assertLogs("psycopg.pool"):  # the pool says each time that it cannot connect
            gone = Database("postgresql://plotarmor_service@127.0.0.1:9/nothing", wait_seconds=0.3)
            self.addCleanup(gone.close)
            with self.assertRaisesRegex(StorageError, "no connection to the database within 0.3 seconds"):
                PostgresActionStore(gone).claim(action(), attempt(), NOW)


def _order(number: int) -> Any:
    return action(f"order-{number}", allowed=2, allowed_same=2)


def _work(url: str, number: int) -> list[tuple[str, bool]]:
    database = Database(url, connections=2)
    try:
        store = PostgresActionStore(database)
        out = []
        for order in range(ORDERS):
            claim = store.claim(_order(order), attempt(f"call-{number}-{order}"), NOW)
            # Every process tries to end a slot with the one effect, also a slot that another one claimed.
            read = {"effect_id": f"refund-{order}", "confirmed_by": ConfirmedBy.READ_BACK}
            got = claim.record.state is ActionState.CLAIMED and store.finish(
                claim.record, ActionState.DONE, NOW, **read
            )
            out.append((claim.outcome.value, bool(got)))
        return out
    finally:
        database.close()


if __name__ == "__main__":
    unittest.main()
