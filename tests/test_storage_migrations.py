"""The migrations: two starts at once, a changed file, a newer database, a failure, and the way back."""

from __future__ import annotations

import threading
import unittest
from dataclasses import replace
from typing import Any

import psycopg

from plotarmor.storage import Database, StorageError, check_migrated, migrate
from plotarmor.storage.migrations import Migration, migrations
from tests.postgres_support import PostgresCase

TABLES = ["action_slots", "api_keys", "events", "migrations", "records", "run_ingest"]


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
