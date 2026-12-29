"""Plain SQL migrations, in `sql/` beside this file: `0001_name.sql`, and `0001_name.down.sql` for the
way back.

- Each migration runs in one transaction, together with the row that says it ran. It is done or not.
- One session at a time migrates a database. Two services that start together wait for each other,
  and the second finds nothing left to do.
- The hash of each file is stored. A file that was changed after it ran stops the start: the database
  is then not what the code expects, and nobody can say what it is.
- A database that is newer than the code stops the start too. Run the newer code, or go back with
  `migrate(..., to=...)`, which drops what the later migrations made, with the data in it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from importlib import resources

from plotarmor.storage.database import Cursor, Database, StorageError

_NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")
_LOCK = 0x504C41524D494752  # "PLARMIGR": one number for all who migrate this database


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sha256: str
    up: str
    down: str | None


def migrations() -> tuple[Migration, ...]:
    """The migrations of this code, in order."""
    folder = resources.files("plotarmor.storage") / "sql"
    files = {item.name: item.read_text(encoding="utf-8") for item in folder.iterdir()}
    found = []
    for name, text in sorted(files.items()):
        match = _NAME.fullmatch(name)
        if match and not name.endswith(".down.sql"):
            sha256 = hashlib.sha256(text.encode()).hexdigest()
            down = files.get(name.removesuffix(".sql") + ".down.sql")
            found.append(Migration(int(match.group(1)), name.removesuffix(".sql"), sha256, text, down))
    if [m.version for m in found] != list(range(1, len(found) + 1)):
        raise StorageError("the migrations are not numbered 0001, 0002, ... without a gap")
    return tuple(found)


def migrate(database: Database, *, to: int | None = None, known: tuple[Migration, ...] | None = None) -> list[str]:
    """Bring the database to version `to`, by default the newest. Returns the names of the migrations
    that ran, with "back from" before one that was undone. The role needs the right to create tables."""
    known = migrations() if known is None else known
    to = len(known) if to is None else to
    if not 0 <= to <= len(known):
        raise StorageError(f"there is no migration {to}: this code has 0 to {len(known)}")
    ran: list[str] = []
    with database.advisory_lock(_LOCK) as connection:
        while True:
            # One transaction for each step, so a failure leaves the steps before it in place.
            with connection.transaction():
                with connection.cursor() as cursor:
                    done = _check(cursor, known)
                    if done == to:
                        return ran
                    if done < to:
                        step = known[done]
                        cursor.execute(step.up.encode())
                        cursor.execute(
                            "INSERT INTO plotarmor.migrations (version, name, sha256) VALUES (%s, %s, %s)",
                            (step.version, step.name, step.sha256),
                        )
                        ran.append(step.name)
                    else:
                        step = known[done - 1]
                        if step.down is None:
                            raise StorageError(f"there is no way back from migration {step.name}")
                        cursor.execute(step.down.encode())
                        cursor.execute("DELETE FROM plotarmor.migrations WHERE version = %s", (step.version,))
                        ran.append(f"back from {step.name}")


def check_migrated(database: Database) -> None:
    """Raise unless the database is at the version of this code. It changes nothing, and any role that
    may read the list can ask."""
    known = migrations()
    with database.anyone() as cursor:
        cursor.execute("SELECT to_regclass('plotarmor.migrations') IS NOT NULL")
        row = cursor.fetchone()
        done = _read(cursor, known) if row and row[0] else 0
    if done != len(known):
        raise StorageError(
            f"the database is at migration {done}, and this code needs {len(known)}. "
            "Run: python -m plotarmor.service migrate"
        )


def _check(cursor: Cursor, known: tuple[Migration, ...]) -> int:
    cursor.execute("CREATE SCHEMA IF NOT EXISTS plotarmor")
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS plotarmor.migrations ("
        "version integer PRIMARY KEY, name text NOT NULL, sha256 text NOT NULL, "
        "applied_at timestamptz NOT NULL DEFAULT clock_timestamp())"
    )
    return _read(cursor, known)


def _read(cursor: Cursor, known: tuple[Migration, ...]) -> int:
    """How many migrations the database has. Raises if they are not the first ones of `known`."""
    cursor.execute("SELECT version, name, sha256 FROM plotarmor.migrations ORDER BY version")
    applied = cursor.fetchall()
    for number, (version, name, sha256) in enumerate(applied, 1):
        if number > len(known) or version != number:
            raise StorageError(
                f"the database has migration {version} ({name}), which this code does not know. It was "
                "migrated by a newer PlotArmor: run that version"
            )
        if (name, sha256) != (known[number - 1].name, known[number - 1].sha256):
            raise StorageError(
                f"migration {name} was changed after it ran on this database. Restore the file: what the "
                "database holds no longer follows from the migrations"
            )
    return len(applied)
