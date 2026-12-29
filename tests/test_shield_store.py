"""The SQLite store: the conformance tests, and what only a file can do wrong."""

from __future__ import annotations

import contextlib
import json
import multiprocessing
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.schema import AcceptedJob, ActionState, ClaimOutcome, Payload, Settlement, TotalRead
from plotarmor.shield import ActionStoreError, SqliteActionStore
from tests.action_store import NOW, ActionStoreConformance, MemoryActionStoreTest, action, attempt

__all__ = ["MemoryActionStoreTest"]  # so that unittest finds it


class StoreCase:
    def setUp(self: Any) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "actions.db"
        super().setUp()

    def open(self: Any, **settings: Any) -> SqliteActionStore:
        store = SqliteActionStore(self.path, **settings)
        self.addCleanup(store.close)
        return store


class SqliteFileTest(StoreCase, unittest.TestCase):
    def test_a_claim_outlives_the_process_and_is_private(self) -> None:
        self.open().claim(action(), attempt(), NOW)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["actions.db"])
        self.assertEqual(len(self.open().find("org-1", "project-1", action().key)), 1)

    def test_a_locked_file_raises_after_the_wait_and_then_works_again(self) -> None:
        store = self.open(busy_seconds=0.05)
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(ActionStoreError, "stayed locked for 0.05 seconds"):
                store.claim(action(), attempt(), NOW)
            other.execute("ROLLBACK")
        self.assertIs(store.claim(action(), attempt(), NOW).outcome, ClaimOutcome.RUN)

    def test_a_full_disk_raises_and_stores_nothing(self) -> None:
        store = self.open()
        record = store.claim(action(), attempt(), NOW).record
        pages = store._own.sqlite.execute("PRAGMA page_count").fetchone()[0]
        store._own.sqlite.execute(f"PRAGMA max_page_count = {pages}")
        with self.assertRaisesRegex(ActionStoreError, "disk of the action store .* is full"):
            for i in range(100):
                store.claim(action(f"order-{i + 2}"), attempt(known_effect_ids=("x" * 200,)), NOW)
        self.assertEqual(list(self.open().find("org-1", "project-1", action().key)), [record])
        # The claim that did not fit is not there, so the write that it was for is still new.
        self.assertIs(store.claim(action(f"order-{i + 2}"), attempt(), NOW).outcome, ClaimOutcome.RUN)

    def test_a_damaged_file_raises_on_opening(self) -> None:
        store = self.open()
        for i in range(200):
            store.claim(action(f"order-{i}"), attempt(), NOW)
        store.close()
        good = self.path.read_bytes()
        middle = len(good) // 2
        for name, bad in {
            "not a database": b"x" * 5_000,
            "cut off": good[:middle],
            "overwritten": good[:middle] + b"\xff" * 4_096 + good[middle + 4_096 :],
        }.items():
            with self.subTest(name):
                self.path.write_bytes(bad)
                with self.assertRaisesRegex(ActionStoreError, "is damaged"):
                    self.open()

    def test_a_record_that_makes_no_sense_raises(self) -> None:
        def broken(change: str, *values: str) -> str:
            store = self.open()
            store.claim(action(allowed=2, allowed_same=2), attempt(), NOW)
            store.claim(action(allowed=2, allowed_same=2), attempt(), NOW)
            with contextlib.closing(sqlite3.connect(self.path)) as other, other:
                other.execute(change, values)
            with self.assertRaises(ActionStoreError) as caught:
                store.claim(action(), attempt(), NOW)
            store.close()
            self.path.unlink()
            return str(caught.exception)

        moved = json.dumps(self.record_of("order-9"))
        self.assertIn("cannot be read", broken("UPDATE slots SET record = replace(record, 'claimed', 'x')"))
        self.assertIn("cannot be read", broken("UPDATE slots SET record = substr(record, 5)"))
        self.assertIn("wrong place", broken("UPDATE slots SET record = ?", moved))
        self.assertIn("slot of an action is missing", broken("DELETE FROM slots WHERE slot = 1"))

    def record_of(self, order: str) -> dict[str, Any]:
        store = self.open()
        record = store.claim(action(order), attempt(), NOW).record.to_dict()
        store.close()
        self.path.unlink()
        return record

    def test_a_replaced_file_raises(self) -> None:
        store = self.open()
        store.claim(action(), attempt(), NOW)
        kept = self.path.rename(self.path.with_name("moved.db"))
        with self.assertRaisesRegex(ActionStoreError, "is gone"):
            store.claim(action(), attempt(), NOW)
        self.open()
        with self.assertRaisesRegex(ActionStoreError, "was replaced"):
            store.claim(action(), attempt(), NOW)
        kept.replace(self.path)
        self.assertIs(store.claim(action(), attempt(), NOW).outcome, ClaimOutcome.WAIT)

    def test_refuses_a_file_of_another_program_and_another_version(self) -> None:
        with contextlib.closing(sqlite3.connect(self.path)) as other, other:
            other.execute("CREATE TABLE theirs (x)")
        with self.assertRaisesRegex(ActionStoreError, "is not an action store"):
            self.open()
        self.path.unlink()
        self.open().close()
        with contextlib.closing(sqlite3.connect(self.path)) as other, other:
            other.execute("PRAGMA user_version = 3")
        with self.assertRaisesRegex(ActionStoreError, "has schema version 3"):
            self.open()

    def test_a_file_with_job_ids_from_before_the_store_checked_for_reuse(self) -> None:
        store = self.open()
        job = AcceptedJob("job-1", Payload.of(None))
        for order in ("order-1", "order-2"):
            slot = store.claim(action(order), attempt(), NOW).record
            self.assertTrue(store.finish(slot, ActionState.ACCEPTED, NOW, job=job))
        store.close()
        with contextlib.closing(sqlite3.connect(self.path)) as other, other:
            other.execute("UPDATE slots SET record = json_remove(record, '$.job.shared')")
        store = self.open()
        for order in ("order-1", "order-2"):
            stored = store.claim(action(order), attempt("repeat"), NOW).record
            self.assertTrue(stored.job.shared)

    def test_a_caller_cannot_drop_a_settlement_or_rename_the_write(self) -> None:
        store = self.open(clock=lambda: 100.0)
        first = store.claim(action(), attempt(lasts=0), NOW).record
        settlement = Settlement("Ana", "I looked", False, 1)
        self.assertTrue(store.finish(first, ActionState.FAILED, NOW, settlement=settlement))
        second = store.claim(action(), attempt("call-2", lasts=0), NOW).record
        forged = replace(second, tool="other", content_sha256="0" * 64, settlements=())
        self.assertTrue(store.finish(forged, ActionState.FAILED, NOW))
        kept = store.find("org-1", "project-1", action().key)[0]
        self.assertEqual((kept.tool, kept.content_sha256, kept.settlements), ("create_refund", action().content_sha256, (settlement,)))

    def test_a_retry_uses_the_stored_record(self) -> None:
        store = self.open(clock=lambda: 100.0)
        first = store.claim(action(), attempt(lasts=0), NOW).record
        settlement = Settlement("Ana", "I looked", False, 1)
        self.assertTrue(store.finish(first, ActionState.FAILED, NOW, settlement=settlement))
        second = store.claim(action(), attempt("call-2", lasts=0), NOW).record
        forged = replace(second, tool="other", content_sha256="0" * 64, settlements=())
        again = store.retry(forged, attempt("call-3", lasts=0), NOW)
        self.assertIsNotNone(again)
        self.assertEqual((again.tool, again.content_sha256, again.settlements), ("create_refund", action().content_sha256, (settlement,)))

    def test_a_caller_cannot_replace_an_accepted_job(self) -> None:
        store = self.open(clock=lambda: 100.0)
        first = store.claim(action("order-1"), attempt(), NOW).record
        second = store.claim(action("order-2"), attempt("call-2"), NOW).record
        job_one = AcceptedJob("job-1", Payload.of({"answer": "one"}))
        self.assertTrue(store.finish(first, ActionState.ACCEPTED, NOW, job=job_one))
        self.assertTrue(store.finish(second, ActionState.ACCEPTED, NOW, job=job_one))
        stored = store.find("org-1", "project-1", first.action_key)[0]
        job_two = AcceptedJob("job-2", Payload.of({"answer": "two"}))
        self.assertTrue(store.finish(stored, ActionState.UNCERTAIN, NOW, job=job_two))
        kept = store.find("org-1", "project-1", first.action_key)[0]
        self.assertEqual((kept.job.job_id, kept.job.shared), ("job-1", True))

    def test_a_file_of_version_1_keeps_its_claims(self) -> None:
        store = self.open()
        record = store.claim(action(), attempt(), NOW).record
        store.close()
        with contextlib.closing(sqlite3.connect(self.path)) as other, other:
            other.execute("DROP INDEX slots_by_total")
            for column in ("total_key", "settles_at_ms"):
                other.execute(f"ALTER TABLE slots DROP COLUMN {column}")
            other.execute("PRAGMA user_version = 1")
        for i in range(2):  # the second time it is of version 2
            store = self.open()
            claim = store.claim(action(), attempt("call-2"), NOW)
            self.assertEqual((claim.outcome, claim.record), (ClaimOutcome.WAIT, record))
            # Nobody knows which totals it moves, so it counts with every one, also of another tool.
            other = action(f"order-{i + 2}", tool="charge")
            store.claim(other, attempt(total=TotalRead("balance", 5.0, 1.0, store.now_ms(), 0)), NOW)
            self.assertIn(record, store.claim(other, attempt("call-2"), NOW).others)

    def test_a_path_that_cannot_be_opened_raises(self) -> None:
        for path in (self.path.parent, self.path.parent / "nowhere" / "actions.db"):
            with self.assertRaisesRegex(ActionStoreError, "cannot open the action store"):
                SqliteActionStore(path)


def _claims(path: Path, start_at: float, answers: Any) -> None:
    """In another process. A new store object for half of the claims, as after a restart."""
    store = SqliteActionStore(path, busy_seconds=30)
    time.sleep(max(0.0, start_at - time.time()))
    got = [
        store.claim(action(allowed=3, allowed_same=3), attempt(f"{os.getpid()}-{i}"), NOW).outcome.value
        for i in range(5)
    ]
    answers.put(got)
    store.close()


def _child_claims(store: SqliteActionStore, answers: Any) -> None:
    answers.put(store.claim(action(), attempt("child"), NOW).outcome.value)


class PlayedClocks(StoreCase):
    """The clocks of the machine are played by the test."""

    def setUp(self: Any) -> None:
        self.steady, self.wall = 500_000, 1_800_000_000.0
        for name, value in (("_steady_ms", lambda: self.steady), ("time.time", lambda: self.wall)):
            patched = mock.patch(f"plotarmor.shield.sqlite.{name}", value)
            patched.start()
            self.addCleanup(patched.stop)
        super().setUp()

    def pass_time(self, ms: int) -> None:
        self.steady += ms


class SqliteConformanceTest(PlayedClocks, ActionStoreConformance, unittest.TestCase):
    pass


class ClockTest(PlayedClocks, unittest.TestCase):
    def outcome(self) -> ClaimOutcome:
        """What a repeat may do now, asked by a process that has just started."""
        return self.open().claim(action(), attempt("call-2"), NOW).outcome

    def test_a_jump_of_the_time_of_day_changes_nothing(self) -> None:
        store = self.open()
        store.claim(action(), attempt(lasts=1_000), NOW)
        self.wall += 86_400
        self.assertIs(self.outcome(), ClaimOutcome.WAIT)
        self.wall -= 10 * 86_400
        self.steady += 1_000
        self.assertIs(self.outcome(), ClaimOutcome.RESOLVE)

    def test_a_restart_of_the_machine_counts_only_the_time_since(self) -> None:
        store = self.open()
        claimed_at = store.claim(action(), attempt(lasts=1_000), NOW).now_ms
        self.steady, self.wall = 200, self.wall + 60
        self.assertIs(self.outcome(), ClaimOutcome.WAIT)
        self.steady += 999
        self.assertIs(self.outcome(), ClaimOutcome.WAIT)
        self.steady += 1
        claim = self.open().claim(action(), attempt("call-3"), NOW)
        self.assertIs(claim.outcome, ClaimOutcome.RESOLVE)
        self.assertEqual(claim.now_ms, claimed_at + 1_000)

    def test_a_replay_can_supply_a_public_clock(self) -> None:
        ticks = iter((500_000, 500_000, 500_250))
        store = SqliteActionStore(self.path, clock=lambda: next(ticks))
        self.addCleanup(store.close)
        first = store.claim(action(), attempt(), NOW)
        self.assertEqual(first.now_ms, 1_800_000_000_000)
        self.assertEqual(store.claim(action(), attempt("call-2"), NOW).outcome, ClaimOutcome.WAIT)



class ProcessTest(StoreCase, unittest.TestCase):
    def test_many_processes_get_as_many_slots_as_allowed(self) -> None:
        """They also create the file at the same time."""
        spawn = multiprocessing.get_context("spawn")
        answers = spawn.Queue()
        start_at = time.time() + 1.5
        workers = [spawn.Process(target=_claims, args=(self.path, start_at, answers)) for _ in range(12)]
        for worker in workers:
            worker.start()
        got = Counter(outcome for _ in workers for outcome in answers.get(timeout=60))
        for worker in workers:
            worker.join(30)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual(got, {"run": 3, "wait": 57})

    @unittest.skipUnless("fork" in multiprocessing.get_all_start_methods(), "needs fork")
    def test_a_forked_child_uses_its_own_connection(self) -> None:
        store = self.open()
        store.claim(action(), attempt(), NOW)
        fork = multiprocessing.get_context("fork")
        answers = fork.Queue()
        child = fork.Process(target=_child_claims, args=(store, answers), daemon=True)
        with store._own.lock:  # another thread of the parent is at work in the store at this moment
            child.start()
            self.assertEqual(answers.get(timeout=10), "wait")
        child.join(30)
        self.assertIs(store.claim(action("order-2"), attempt(), NOW).outcome, ClaimOutcome.RUN)

    def test_a_second_store_in_the_same_process_does_not_break_a_lock(self) -> None:
        """Closing any handle of a file drops all POSIX locks that the process has on it."""
        self.open()
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None)) as ours:
            ours.execute("BEGIN IMMEDIATE")
            opened = threading.Thread(target=self._open_while_locked)
            opened.start()
            opened.join()
            answers = multiprocessing.get_context("spawn").Queue()
            other = multiprocessing.get_context("spawn").Process(target=_try_lock, args=(self.path, answers))
            other.start()
            self.assertEqual(answers.get(timeout=30), "database is locked")
            other.join(30)

    def _open_while_locked(self) -> None:
        with self.assertRaisesRegex(ActionStoreError, "stayed locked"):
            SqliteActionStore(self.path, busy_seconds=0.01)


def _try_lock(path: Path, answers: Any) -> None:
    with contextlib.closing(sqlite3.connect(path, timeout=0.01, isolation_level=None)) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")
            answers.put("locked it")
        except sqlite3.OperationalError as exc:
            answers.put(str(exc))


if __name__ == "__main__":
    unittest.main()
