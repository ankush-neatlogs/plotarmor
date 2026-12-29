"""The migrations: two starts at once, a changed file, a newer database, a failure, and the way back."""

from __future__ import annotations

import threading
import unittest
from dataclasses import replace
from typing import Any

import psycopg

from plotarmor.canonical import canonical_json
from plotarmor.schema import ActionRecord, ActionState, ConfirmedBy, Payload, TotalRead
from plotarmor.storage import Database, PostgresActionStore, StorageError, check_migrated, migrate
from plotarmor.storage.migrations import Migration, migrations
from tests.action_store import NOW, action, attempt
from tests.postgres_support import PostgresCase

TABLES = ["action_slots", "api_keys", "audit_events", "certificate_keys", "events", "migrations", "records", "run_ingest"]


class MigrationTest(PostgresCase):
    MIGRATED = False

    def setUp(self) -> None:
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("DROP SCHEMA IF EXISTS plotarmor CASCADE")
        self.admin = Database(self.admin_url, connections=2, statement_seconds=60)
        self.addCleanup(self.admin.close)

    def tables(self) -> list[str]:
        with psycopg.connect(self.admin_url) as connection:
            rows = connection.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'plotarmor'").fetchall()
        return sorted(name for (name,) in rows)

    def test_the_files_are_numbered_and_each_has_a_way_back(self) -> None:
        known = migrations()
        self.assertEqual([m.version for m in known], list(range(1, len(known) + 1)))
        self.assertEqual([m.name for m in known if m.down is None], [])

    def test_two_services_that_start_at_once_migrate_once(self) -> None:
        gate, ran, errors = threading.Barrier(2), [], []

        def start() -> None:
            database = Database(self.admin_url, connections=1, statement_seconds=60)
            try:
                gate.wait()
                ran.append(migrate(database))
            except Exception as exc:  # noqa: BLE001 - the test shows it
                errors.append(exc)
            finally:
                database.close()

        threads = [threading.Thread(target=start) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        names = [m.name for m in migrations()]
        self.assertEqual(sorted(ran, key=len), [[], names])
        self.assertEqual(self.tables(), TABLES)
        self.assertEqual(migrate(self.admin), [])

    def test_a_changed_file_stops_the_start(self) -> None:
        migrate(self.admin)
        first, *rest = migrations()
        changed = (replace(first, sha256="0" * 64), *rest)
        with self.assertRaisesRegex(StorageError, "0001_first was changed after it ran"):
            migrate(self.admin, known=changed)

    def test_a_database_of_a_newer_version_stops_the_start(self) -> None:
        later = Migration(len(migrations()) + 1, "9999_later", "1" * 64, "CREATE TABLE plotarmor.later ()", None)
        migrate(self.admin, known=(*migrations(), later))
        for check in (migrate, check_migrated):
            with self.assertRaisesRegex(StorageError, "which this code does not know"):
                check(self.admin)
        with self.assertRaisesRegex(StorageError, "no way back from migration 9999_later"):
            migrate(self.admin, known=(*migrations(), later), to=len(migrations()))

    def test_a_migration_that_fails_leaves_nothing_of_itself(self) -> None:
        """The known bad case: its first statement works and its second does not."""
        bad = Migration(
            len(migrations()) + 1, "9999_bad", "2" * 64, "CREATE TABLE plotarmor.half (); SELECT 1 / 0", None
        )
        with self.assertRaises(psycopg.errors.DivisionByZero):
            migrate(self.admin, known=(*migrations(), bad))
        self.assertEqual(self.tables(), TABLES)
        check_migrated(self.admin)

    def test_the_way_back_drops_what_a_migration_made_and_the_way_forward_works_again(self) -> None:
        names = [m.name for m in migrations()]
        self.assertEqual(migrate(self.admin), names)
        self.assertEqual(migrate(self.admin, to=0), [f"back from {name}" for name in reversed(names)])
        self.assertEqual(self.tables(), ["migrations"])
        with self.assertRaisesRegex(StorageError, "is at migration 0, and this code needs"):
            check_migrated(self.admin)
        self.assertEqual(migrate(self.admin), names)
        self.assertEqual(self.tables(), TABLES)

    def test_writes_from_before_jobs_and_totals_stay_and_the_way_back_forgets_none(self) -> None:
        """The rows are as the older code stored them. A lost one would let its write be made again."""
        migrate(self.admin, to=3)
        old = {}
        states = (("claimed", None, None), ("uncertain", None, 5), ("done", "response", 5), ("failed", None, 5))
        with psycopg.connect(self.admin_url) as connection:
            for state, by, finished in states:
                order = action(state)
                # A NUL character and what looks like one: Postgres cannot read the first from JSON.
                result = Payload.of(["a\0b", "\\", "\\u0000", "\\\0\"", '{"tool": 1}']) if state == "done" else None
                record = ActionRecord(
                    order.org_id, order.project_id, order.key, 1, 1, ActionState(state), order.tool,
                    order.content_sha256, attempt(), None, result, ConfirmedBy(by) if by else None, finished,
                )  # fmt: skip
                old[state] = record
                connection.execute(
                    "INSERT INTO plotarmor.action_slots (org_id, project_id, action_key, slot, target_key, state, "
                    "record) VALUES (%s, %s, %s, 1, %s, %s, %s)",
                    (order.org_id, order.project_id, order.key, order.target_key, state, canonical_json(record.to_dict())),
                )
        self.assertEqual(migrate(self.admin), ["0004_jobs_and_totals", "0005_audit_and_certificate_keys"])
        self.migrate()
        store = PostgresActionStore(self.database())
        for state, record in old.items():
            order = action(state)
            self.assertEqual(store.find(order.org_id, order.project_id, order.key), (record,))
        # Nobody knows which number they moved, so each stands beside a new total.
        total = TotalRead("balance", 10.0, 1.0, NOW, 0)
        first = store.claim(action("new"), attempt(total=total), NOW)
        self.assertEqual(first.outcome, "run")
        others = store.claim(action("new"), attempt("call-2", total=total), NOW).others
        self.assertEqual({other.action_key for other in others}, {record.action_key for record in old.values()})

        with self.assertRaisesRegex(psycopg.errors.RaiseException, "going back would forget it"):
            migrate(self.admin, to=3)
        with self.assertRaisesRegex(StorageError, "is at migration 4, and this code needs 5"):
            check_migrated(self.admin)
        self.assertEqual(len(store.find(first.record.org_id, first.record.project_id, first.record.action_key)), 1)
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("DELETE FROM plotarmor.action_slots WHERE action_key = %s", (first.record.action_key,))
        self.assertEqual(migrate(self.admin, to=3), ["back from 0004_jobs_and_totals"])
        with psycopg.connect(self.admin_url) as connection:
            rows = connection.execute("SELECT state, record FROM plotarmor.action_slots").fetchall()
        self.assertEqual(dict(rows), {state: canonical_json(record.to_dict()) for state, record in old.items()})
        self.assertEqual(migrate(self.admin), ["0004_jobs_and_totals", "0005_audit_and_certificate_keys"])

    def test_the_service_can_check_the_version_and_cannot_migrate(self) -> None:
        self.migrate()
        service: Any = self.database()
        check_migrated(service)
        service.check_role()
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("DELETE FROM plotarmor.migrations")
        with self.assertRaisesRegex(StorageError, "Run: python -m plotarmor.service migrate"):
            check_migrated(service)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            migrate(service)

    def test_the_service_refuses_a_role_that_is_above_the_policies(self) -> None:
        self.migrate()
        with self.assertRaisesRegex(StorageError, "postgres is not held to row-level security"):
            self.admin.check_role()


if __name__ == "__main__":
    unittest.main()
