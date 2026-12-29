"""`plotarmor settle`: list the writes in doubt, and settle one of them. docs/shield.md explains it."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from plotarmor.cli.snapshot import snapshot
from plotarmor.schema import ActionRecord
from plotarmor.shield import ActionStoreError, CannotSettle, SqliteActionStore, settle, write_name


def main(
    file: str,
    write: str | None,
    *,
    happened: bool | None,
    person: str | None,
    reason: str | None,
    effect_id: str | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """Raises CannotSettle or ActionStoreError."""
    if not Path(file).is_file():
        raise CannotSettle(f"there is no file {file}")  # the store would make a new one
    if write is None:
        if happened is not None or person or reason or effect_id:
            raise CannotSettle("name the write that you settle. Without any option, you get the list")
        out("\n".join(_line(record, age_ms, wait_ms) for record, age_ms, wait_ms in _pending(file)) or "No write is in doubt.")
        return 0
    store = SqliteActionStore(file)
    try:
        record = _named(write, [record for record, _ in store.in_doubt()])
        if happened is None:
            raise CannotSettle("say --happened or --did-not-happen")
        if not person or not reason:
            raise CannotSettle("say who you are and how you know it, with --by and --reason")
        settled = settle(
            store,
            record.org_id,
            record.project_id,
            record.action_key,
            record.slot,
            happened=happened,
            person=person,
            reason=reason,
            effect_id=effect_id,
        )
    finally:
        store.close()
    then = "It is done, and the agent is told so." if happened else "It did not happen. The next call makes it."
    out(f"{write_name(settled)}  {settled.tool}: {then}")
    return 0


def _pending(file: str) -> list[tuple[ActionRecord, int, int]]:
    """List unclear writes, including those that still need time before settlement."""
    try:
        with snapshot(file) as copy:
            store = SqliteActionStore(copy)
            try:
                with closing(sqlite3.connect(copy)) as db:
                    places = db.execute("SELECT org_id, project_id, action_key FROM slots").fetchall()
                now = store.now_ms()
                found: dict[tuple[str, str, str, int], ActionRecord] = {}
                for org_id, project_id, action_key in places:
                    for record in store.find(org_id, project_id, action_key):
                        if record.state.value in ("claimed", "uncertain"):
                            found[(org_id, project_id, action_key, record.slot)] = record
                return sorted(
                    (
                        (record, now - (record.finished_at_ms or record.attempt.at_ms), record.attempt.over_at_ms - now)
                        for record in found.values()
                    ),
                    key=lambda item: (item[2] > 0, -item[1]),
                )
            finally:
                store.close()
    except (sqlite3.Error, ActionStoreError) as exc:
        raise CannotSettle(f"{file} cannot be read as a file with claims: {exc}") from exc


def _in_doubt(file: str) -> list[tuple[ActionRecord, int]]:
    """A list of writes that are old enough for a person to settle."""
    return [(record, age_ms) for record, age_ms, wait_ms in _pending(file) if wait_ms <= 0]


def _named(write: str, records: list[ActionRecord]) -> ActionRecord:
    key, _, slot = write.partition("/")
    found = [r for r in records if key and r.action_key.startswith(key) and slot in ("", str(r.slot))]
    if not found:
        raise CannotSettle(f"no write in doubt is called {write}. Without a name, you get the list")
    if len(found) > 1:
        raise CannotSettle(f"{write} is not clear. It can be {' or '.join(map(write_name, found))}")
    return found[0]


def _line(record: ActionRecord, age_ms: int, wait_ms: int = 0) -> str:
    call = f"{record.attempt.call_id} in {record.attempt.run_id}"
    line = f"{write_name(record)}  {record.tool}  {record.org_id}/{record.project_id}  {call}  {_age(age_ms)} ago"
    if wait_ms > 0:
        when = datetime.fromtimestamp((time.time() * 1000 + wait_ms) / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        line += f"  can be settled from {when}"
    return line


def _age(ms: int) -> str:
    seconds = ms // 1000
    for size, name, small, small_name in ((86_400, "d", 3_600, "h"), (3_600, "h", 60, "min"), (60, "min", 1, "s")):
        if seconds >= size:
            return f"{seconds // size} {name} {seconds % size // small} {small_name}"
    return f"{seconds} s"
