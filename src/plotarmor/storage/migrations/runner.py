from __future__ import annotations

from datetime import date, timedelta
from hashlib import sha256
from importlib.resources import files
import re
from typing import Any

from plotarmor.storage.database import Database


class MigrationError(RuntimeError):
    pass


_MIGRATION = re.compile(r"^(?P<version>\d+_[a-z0-9_]+)\.sql$")


class MigrationRunner:
    """Apply checked SQL migrations while one PostgreSQL session owns the lock."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def migrations(self) -> list[tuple[str, str, str, str]]:
        directory = files("plotarmor.storage.migrations")
        found: list[tuple[str, str, str, str]] = []
        for item in directory.iterdir():
            match = _MIGRATION.fullmatch(item.name)
            if match is None:
                continue
            down = directory.joinpath(f"{match.group('version')}.down.sql")
            if not down.is_file():
                raise MigrationError(f"missing rollback for {item.name}")
            up_bytes = item.read_bytes()
            down_bytes = down.read_bytes()
            found.append(
                (
                    match.group("version"),
                    up_bytes.decode(),
                    sha256(up_bytes).hexdigest(),
                    sha256(down_bytes).hexdigest(),
                )
            )
        return sorted(found)

    def apply(self) -> None:
        connection = self.database.connect()
        connection.autocommit = True
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(hashtextextended('plotarmor:migrations', 0))")
                try:
                    cursor.execute("CREATE SCHEMA IF NOT EXISTS plotarmor")
                    cursor.execute(
                        "CREATE TABLE IF NOT EXISTS plotarmor.schema_migrations ("
                        "version text PRIMARY KEY, checksum text NOT NULL, "
                        "down_checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())"
                    )
                    for version, sql_text, checksum, down_checksum in self.migrations():
                        self._apply_one(cursor, version, sql_text, checksum, down_checksum)
                    self.ensure_event_partitions(cursor)
                finally:
                    cursor.execute("SELECT pg_advisory_unlock(hashtextextended('plotarmor:migrations', 0))")
        finally:
            connection.close()

    def rollback(self, version: str | None = None) -> str:
        connection = self.database.connect()
        connection.autocommit = True
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(hashtextextended('plotarmor:migrations', 0))")
                try:
                    cursor.execute(
                        "SELECT version, checksum, down_checksum FROM plotarmor.schema_migrations "
                        "ORDER BY version DESC LIMIT 1"
                    )
                    row = cursor.fetchone()
                    if row is None:
                        raise MigrationError("no migration is applied")
                    applied, checksum, down_checksum = row
                    if version is not None and version != applied:
                        raise MigrationError(f"only the latest migration can roll back: {applied}")
                    current = {item[0]: item for item in self.migrations()}.get(applied)
                    if current is None or current[2] != checksum or current[3] != down_checksum:
                        raise MigrationError(f"migration files changed for {applied}")
                    directory = files("plotarmor.storage.migrations")
                    down_sql = directory.joinpath(f"{applied}.down.sql").read_text()
                    with connection.transaction():
                        cursor.execute(down_sql)
                    return applied
                finally:
                    cursor.execute("SELECT pg_advisory_unlock(hashtextextended('plotarmor:migrations', 0))")
        finally:
            connection.close()

    def _apply_one(
        self, cursor: Any, version: str, sql_text: str, checksum: str, down_checksum: str
    ) -> None:
        cursor.execute(
            "SELECT checksum, down_checksum FROM plotarmor.schema_migrations WHERE version = %s",
            (version,),
        )
        row = cursor.fetchone()
        if row is not None:
            if tuple(row) != (checksum, down_checksum):
                raise MigrationError(f"migration checksum changed for {version}")
            return
        with cursor.connection.transaction():
            cursor.execute(sql_text)
            cursor.execute(
                "INSERT INTO plotarmor.schema_migrations(version, checksum, down_checksum) "
                "VALUES (%s, %s, %s)",
                (version, checksum, down_checksum),
            )

    @staticmethod
    def ensure_event_partitions(cursor: Any, today: date | None = None) -> None:
        month = (today or date.today()).replace(day=1)
        for _ in range(2):
            next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
            cursor.execute(
                "SELECT 1 FROM plotarmor.events_default "
                "WHERE occurred_at >= %s::date AND occurred_at < %s::date LIMIT 1",
                (month, next_month),
            )
            if cursor.fetchone() is None:
                name = f"events_{month.year:04d}_{month.month:02d}"
                cursor.execute(
                    f'CREATE TABLE IF NOT EXISTS plotarmor."{name}" '
                    "PARTITION OF plotarmor.events FOR VALUES FROM (%s) TO (%s)",
                    (month, next_month),
                )
            month = next_month
