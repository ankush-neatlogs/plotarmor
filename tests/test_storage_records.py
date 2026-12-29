"""The event store and the record store in Postgres, through the interfaces that the other lanes use."""

from __future__ import annotations

import json
import threading
import unittest
from dataclasses import replace
from unittest.mock import MagicMock, patch

import psycopg

from plotarmor.contract import ContractError
from plotarmor.engine import check_run
from plotarmor.interfaces import Conflict
from plotarmor.passport import finalize, open_passport
from plotarmor.runtime import to_run
from plotarmor.schema import AgentVersion, Event, Mode, Passport, Plane, PriceTable, RunContext, RunStarted
from plotarmor.storage import PostgresEventStore, PostgresRecordStore, StorageError
from plotarmor.storage.records import fields_of, record_id
from tests.certificate_support import good_run
from tests.postgres_support import PostgresCase

ORG, PROJECT = "org-1", "project-1"


def started(run_id: str, org: str = ORG, agent: str = "agent", plane: Plane = Plane.BUILD) -> Event:
    context = RunContext(org, PROJECT, run_id, AgentVersion(agent, "1"), plane, Mode.OBSERVE)
    return Event(org, PROJECT, run_id, 1, 1_000, RunStarted(context, ()))


class StoredIdentityTest(unittest.TestCase):
    def row(self, **columns: object) -> MagicMock:
        database = MagicMock()
        cursor = database.project.return_value.__enter__.return_value

        def select(query: str, params: tuple[object, ...]) -> None:
            names = query.removeprefix("SELECT ").partition(" FROM")[0].split(", ")
            row = tuple(columns[name] for name in names)
            cursor.fetchone.return_value = row
            cursor.fetchall.return_value = [row]

        cursor.execute.side_effect = select
        return database

    def test_a_passport_cannot_redirect_a_lookup_or_appear_in_another_project(self) -> None:
        for passport in (open_passport(started("run-1", org="private")), open_passport(started("run-2"))):
            database = self.row(
                position=1, record_id="run-1", record=json.dumps(passport.to_dict()), sha256=passport.digest()
            )
            records = PostgresRecordStore(database)
            with self.subTest(passport.run_id, read="get"):
                with self.assertRaises(StorageError) as caught:
                    records.get(ORG, PROJECT, Passport, "run-1")
                self.assertNotIn("private", str(caught.exception))
            with self.subTest(passport.run_id, read="list"), self.assertRaises(StorageError):
                records.list(ORG, PROJECT, Passport)

    def test_a_missing_receipt_time_cannot_close_a_replay(self) -> None:
        database = MagicMock()
        cursor = database.project.return_value.__enter__.return_value
        for row in (None, (None,)):
            cursor.fetchone.return_value = row
            with self.subTest(row=row), PostgresEventStore(database).snapshot(ORG, PROJECT) as snapshot:
                with self.assertRaises(StorageError):
                    snapshot.latest_received_ms(ORG, PROJECT, ("run-1",))

    def test_the_digest_of_the_record_must_match(self) -> None:
        passport = open_passport(started("run-1"))
        for digest in (passport.digest(), "0" * 64):
            records = PostgresRecordStore(self.row(record=json.dumps(passport.to_dict()), sha256=digest))
            if digest == passport.digest():
                self.assertEqual(records.get(ORG, PROJECT, Passport, "run-1"), passport)
            else:
                with self.assertRaises(StorageError):
                    records.get(ORG, PROJECT, Passport, "run-1")

    def test_a_final_passport_cannot_hide_a_lost_result(self) -> None:
        run = good_run()
        passport = finalize(run, "run-1", result=check_run(to_run(run)))
        database = MagicMock()
        cursor = database.project.return_value.__enter__.return_value
        cursor.fetchone.return_value = (passport.digest(), json.dumps(passport.to_dict()))
        result = check_run(to_run(run))
        cursor.fetchall.side_effect = [
            [("RunResult", passport.run_id, passport.result_sha256, json.dumps(result.to_dict()))],
            [],
        ]
        records = PostgresRecordStore(database)
        scope = (passport.org_id, passport.project_id)
        self.assertEqual(records.get(*scope, Passport, passport.run_id), passport)
        with self.assertRaises(StorageError):
            records.get(*scope, Passport, passport.run_id)

    def test_events_must_match_the_project_run_and_sequence_of_the_row(self) -> None:
        event = started("run-1")
        for org, run, seq in (("org-2", "run-1", 1), (ORG, "run-2", 1), (ORG, "run-1", 2)):
            database = self.row(seq=seq, event=json.dumps(event.to_dict()), sha256=event.digest())
            with self.subTest(org=org, run=run, seq=seq), self.assertRaises(StorageError):
                PostgresEventStore(database).read(org, PROJECT, run)


class StoreCase(PostgresCase):
    def setUp(self) -> None:
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("TRUNCATE plotarmor.events, plotarmor.records, plotarmor.run_ingest")
        self.pool = self.database()
        self.events, self.records = PostgresEventStore(self.pool), PostgresRecordStore(self.pool)


class EventStoreTest(StoreCase):
    def test_events_come_back_as_they_were_stored_and_in_order(self) -> None:
        run = good_run()
        for event in reversed(run):
            self.events.append(event)
        scope = (run[0].org_id, run[0].project_id, run[0].run_id)
        self.assertEqual(list(self.events.read(*scope)), run)
        self.assertEqual(list(self.events.read(*scope, after_seq=3)), run[3:])
        self.assertEqual(list(self.events.read(*scope, limit=2)), run[:2])
        self.assertEqual(list(self.events.read("org-other", *scope[1:])), [])
        with self.assertRaisesRegex(ContractError, "already has event 2"):
            self.events.append(run[1])

    def test_one_snapshot_sees_no_later_commit_on_any_page_or_run(self) -> None:
        run = good_run()
        scope = (run[0].org_id, run[0].project_id)
        self.events.add(*scope, "run-1", run[:-1])
        with self.events.snapshot(*scope) as snapshot:
            self.assertEqual(list(snapshot.read(*scope, "run-1")), run[:-1])
            self.events.append(run[-1])
            self.events.append(good_run("run-2")[0])
            self.assertEqual(list(snapshot.read(*scope, "run-1", run[-2].seq)), [])
            self.assertEqual(list(snapshot.read(*scope, "run-2")), [])
        self.assertEqual(list(self.events.read(*scope, "run-1")), run)
        self.assertEqual(len(self.events.read(*scope, "run-2")), 1)

    def test_text_that_a_database_could_change_is_kept_exactly(self) -> None:
        strange = started("run-\u00e9\U0001f600 \\u0000 '\"; DROP TABLE plotarmor.events; --")
        self.events.append(strange)
        self.assertEqual(list(self.events.read(ORG, PROJECT, strange.run_id)), [strange])

    def test_a_batch_is_stored_whole_or_not_at_all(self) -> None:
        run = good_run()
        scope = (run[0].org_id, run[0].project_id, run[0].run_id)
        self.assertEqual(self.events.add(*scope, run[:2]), 2)
        self.assertEqual(self.events.add(*scope, run[:4]), 2)
        self.assertEqual(self.events.add(*scope, []), 0)
        other = replace(run[5], seq=3)
        with self.assertRaisesRegex(Conflict, "already has another event 3"):
            self.events.add(*scope, [*run[4:], other])
        self.assertEqual(len(self.events.read(*scope)), 4)
        with self.assertRaisesRegex(ContractError, "belongs to another run or project"):
            self.events.add(scope[0], scope[1], "run-other", run[4:])

    def test_a_final_boundary_waits_for_a_batch_that_already_started(self) -> None:
        run = good_run()
        scope = (run[0].org_id, run[0].project_id, run[0].run_id)
        checked, release, boundary_done = threading.Event(), threading.Event(), threading.Event()
        batch_store = PostgresEventStore(self.database(connections=1, statement_seconds=30))
        boundary_store = PostgresEventStore(self.database(connections=1, statement_seconds=30))
        original = batch_store._insert
        errors: list[BaseException] = []

        def delayed(*args: object, **kwargs: object) -> int:
            checked.set()
            if not release.wait(10):
                raise TimeoutError("the test did not release the event batch")
            return original(*args, **kwargs)  # type: ignore[arg-type]

        def send_batch() -> None:
            try:
                batch_store.add(*scope, run[:1])
            except BaseException as exc:  # noqa: BLE001 - the test reports the worker failure
                errors.append(exc)

        def close_ingest() -> None:
            try:
                boundary_store.add(*scope, [], complete=True)
            except BaseException as exc:  # noqa: BLE001 - the test reports the worker failure
                errors.append(exc)
            finally:
                boundary_done.set()

        with patch.object(batch_store, "_insert", side_effect=delayed):
            batch = threading.Thread(target=send_batch)
            batch.start()
            self.assertTrue(checked.wait(10))
            boundary = threading.Thread(target=close_ingest)
            boundary.start()
            try:
                self.assertFalse(boundary_done.wait(5))
            finally:
                release.set()
            batch.join(10)
            boundary.join(10)
        self.assertEqual(errors, [])
        self.assertFalse(batch.is_alive() or boundary.is_alive())
        self.assertEqual(list(batch_store.read(*scope)), run[:1])


class RecordStoreTest(StoreCase):
    def test_a_record_is_stored_once_and_another_one_under_its_id_is_a_conflict(self) -> None:
        table = PriceTable("1", {}, {"create_refund": 5})
        for _ in range(2):
            self.records.put(ORG, PROJECT, table)
        self.assertEqual(self.records.get(ORG, PROJECT, PriceTable, table.digest()), table)
        self.assertIsNone(self.records.get(ORG, PROJECT, PriceTable, "0" * 64))
        self.assertIsNone(self.records.get("org-other", PROJECT, PriceTable, table.digest()))
        self.assertIsNone(self.records.get(ORG, PROJECT, Passport, table.digest()))
        self.assertEqual(len(self.records.list(ORG, PROJECT, PriceTable).records), 1)

    def test_an_open_passport_is_replaced_once_by_its_final_form(self) -> None:
        opened = open_passport(started("run-1"))
        final = replace(_final(opened), last_seq=7)
        self.records.put(ORG, PROJECT, opened)
        self.records.put(ORG, PROJECT, opened)
        with self.assertRaises(Conflict):
            self.records.put(ORG, PROJECT, replace(opened, last_seq=2))
        self.records.put(ORG, PROJECT, final)
        self.assertEqual(self.records.get(ORG, PROJECT, Passport, "run-1"), final)
        for other in (opened, replace(final, last_seq=8)):
            with self.assertRaises(Conflict):
                self.records.put(ORG, PROJECT, other)
        self.assertEqual(self.records.list(ORG, PROJECT, Passport).records, (final,))

    def test_a_record_is_stored_for_its_owner_only(self) -> None:
        with self.assertRaisesRegex(ContractError, "belongs to another organization or project"):
            self.records.put("org-other", PROJECT, open_passport(started("run-1")))
        self.assertEqual(self.records.list("org-other", PROJECT, Passport).records, ())

    def test_lists_are_newest_first_in_pages_and_by_exact_values(self) -> None:
        runs = [f"run-{number}" for number in range(7)]
        for number, run_id in enumerate(runs):
            agent, plane = ("mail" if number % 3 == 0 else "refund"), (Plane.BUILD if number < 4 else Plane.PRODUCTION)
            self.records.put(ORG, PROJECT, open_passport(started(run_id, agent=agent, plane=plane)))
        self.records.put("org-2", PROJECT, open_passport(started("run-theirs", org="org-2")))
        seen, cursor = [], None
        for size in (3, 3, 1):
            page = self.records.list(ORG, PROJECT, Passport, cursor=cursor, limit=3)
            self.assertEqual(len(page.records), size)
            seen += [passport.run_id for passport in page.records]
            cursor = page.next_cursor
        self.assertEqual((seen, cursor), (runs[::-1], None))

        def listed(**where: str) -> list[str]:
            return [p.run_id for p in self.records.list(ORG, PROJECT, Passport, where=where).records]

        self.assertEqual(listed(**{"agent.name": "mail"}), ["run-6", "run-3", "run-0"])
        self.assertEqual(listed(**{"agent.name": "mail", "plane": "production"}), ["run-6"])
        self.assertEqual(listed(run_id="run-2"), ["run-2"])
        self.assertEqual(listed(final="false", last_seq="1"), runs[::-1])
        self.assertEqual(listed(final="true"), [])
        self.assertEqual(listed(run_id="run-theirs"), [])
        self.assertEqual(listed(**{"agent.name": "mail' OR '1'='1"}), [])
        self.assertEqual(len(self.records.list(ORG, PROJECT, Passport, limit=100_000).records), 7)
        for bad in ({"limit": 0}, {"cursor": "nonsense"}, {"cursor": "YWZ0ZXItMw"}):
            with self.assertRaises(ContractError):
                self.records.list(ORG, PROJECT, Passport, **bad)  # type: ignore[arg-type]

    def test_what_a_list_is_filtered_by(self) -> None:
        opened = open_passport(started("run-1"))
        fields = fields_of(opened)
        self.assertEqual(fields["agent.name"], "agent")
        self.assertEqual((fields["final"], fields["plane"], fields["last_seq"]), ("false", "build", "1"))
        self.assertNotIn("sections", fields)
        self.assertEqual(record_id(opened), "run-1")


def _final(opened: Passport) -> Passport:
    return finalize([started(opened.run_id)], opened.run_id)


if __name__ == "__main__":
    unittest.main()
