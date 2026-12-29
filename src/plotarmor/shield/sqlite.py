"""The ActionStore in one SQLite file, for the threads and processes of one machine.

- A method that returns has flushed its change to the disk. One that raises has normally changed nothing,
  but nobody may rely on that.
- The file uses a rollback journal and not a WAL. It is slower, but the claims are always in this one
  file, so a copy of it is complete.
- Put it on a local disk. The file locks of a network file system cannot be trusted.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path

from plotarmor.canonical import canonical_json
from plotarmor.contract import ContractError
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ExternalAction,
    Payload,
    Settlement,
)
from plotarmor.shield import rules

APPLICATION_ID = 0x504C4152  # "PLAR"
SCHEMA_VERSION = 2
_CREATE = (
    # The rows live in the primary key itself, so there is no index of it that could miss one.
    """CREATE TABLE slots (
        org_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        action_key TEXT NOT NULL,
        slot INTEGER NOT NULL,
        target_key TEXT NOT NULL,
        effect_id TEXT,
        record TEXT NOT NULL,
        total_key TEXT,
        settles_at_ms INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (org_id, project_id, action_key, slot)
    ) WITHOUT ROWID""",
    "CREATE INDEX slots_by_target ON slots (org_id, project_id, target_key, effect_id)",
    "CREATE INDEX slots_by_total ON slots (org_id, project_id, total_key, settles_at_ms)",
    # One row. The time of the store is offset_ms + the steady clock, and never earlier than last_ms.
    "CREATE TABLE clock (offset_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL)",
    f"PRAGMA application_id = {APPLICATION_ID}",
    f"PRAGMA user_version = {SCHEMA_VERSION}",
)
# From version 1, which knew no totals. So nobody knows which ones its writes moved, and a blank key says so.
_FROM_1 = (
    "ALTER TABLE slots ADD COLUMN total_key TEXT",
    "ALTER TABLE slots ADD COLUMN settles_at_ms INTEGER NOT NULL DEFAULT 0",
    "UPDATE slots SET total_key = '', settles_at_ms = settles_at(record)",
    "CREATE INDEX slots_by_total ON slots (org_id, project_id, total_key, settles_at_ms)",
    "PRAGMA user_version = 2",
)
_JOB_ID = "json_extract(record, '$.job.job_id')"
_ACTION = "org_id = ? AND project_id = ? AND action_key = ?"
_TARGET = "org_id = ? AND project_id = ? AND target_key = ?"


class ActionStoreError(Exception):
    """The store could not do its work. The message says what happened and what to do."""


class _Connection:
    """The connection of one process. A forked child must not use the one of its parent."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        self.lock = threading.Lock()
        self.sqlite: sqlite3.Connection | None = None


class SqliteActionStore:
    """`busy_seconds` is how long a call waits for other processes before it raises. `clock` counts
    seconds, and is for a simulation that has its own time: all users of the file must share it."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        busy_seconds: float = 5.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock = clock
        self._path = Path(path).absolute()
        self._busy_seconds = busy_seconds
        self._parents: list[_Connection] = []
        self._own = _Connection()
        try:
            self._own.sqlite = self._connect("rwc")
            self._file = self._identity()
        except sqlite3.Error as exc:
            raise self._explained(exc) from exc
        with self._transaction() as connection:
            self._prepare(connection)

    def close(self) -> None:
        with self._own.lock:
            self._disconnect(self._own)

    # --- The interface ---

    def now_ms(self) -> int:
        with self._transaction() as connection:
            return self._now(connection)

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        return self.claim_batch((action,), (attempt,), now_ms)[0]

    def claim_batch(
        self, actions: Sequence[ExternalAction], attempts: Sequence[Attempt], now_ms: int
    ) -> tuple[Claim, ...]:
        if len(actions) != len(attempts) or not actions:
            raise ValueError("claim_batch needs the same non-empty number of actions and attempts")
        with self._transaction() as connection:
            now = self._now(connection)
            working: dict[str, list[ActionRecord]] = {}
            pending: list[tuple[Claim, ExternalAction]] = []
            for action, attempt in zip(actions, attempts, strict=True):
                slots = working.setdefault(
                    action.key, list(self._slots(connection, action.org_id, action.project_id, action.key))
                )
                for slot in tuple(slots):
                    if slot.job and not slot.job.shared and slot.state in rules.OPEN:
                        checked = self._mark_shared(connection, slot, slot.job)
                        if checked != slot:
                            self._save(connection, checked, action.target_key)
                            slots[:] = self._slots(connection, action.org_id, action.project_id, action.key)
                claim = rules.decide(action, rules.on_store_clock(attempt, now_ms, now), slots, now)
                pending.append((claim, action))
                if claim.outcome is ClaimOutcome.RUN:
                    slots.append(claim.record)
            hard = any(claim.outcome in (ClaimOutcome.RESOLVE, ClaimOutcome.WAIT, ClaimOutcome.CONFLICT) for claim, _ in pending)
            if hard:
                pending = [
                    (
                        claim
                        if claim.outcome is not ClaimOutcome.RUN
                        else replace(claim, outcome=ClaimOutcome.CONFLICT),
                        action,
                    )
                    for claim, action in pending
                ]
            else:
                for claim, action in pending:
                    if claim.outcome is ClaimOutcome.RUN:
                        self._save(connection, claim.record, action.target_key)
            out = []
            for claim, action in pending:
                if claim.outcome is not ClaimOutcome.RUN:
                    out.append(replace(claim, others=self._others(connection, claim.record, action.target_key)))
                else:
                    out.append(claim)
            return tuple(out)

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        rules.check_open(record)
        with self._transaction() as connection:
            stored, target_key = self._stored(connection, record)
            if stored is None or rules.has_moved_on(stored, record):
                return None
            rules.check_may_run_again(stored)
            again = rules.tried_again(stored, rules.on_store_clock(attempt, now_ms, self._now(connection)))
            self._save(connection, again, target_key)
            return again

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        now_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        extra_effect_ids: tuple[str, ...] = (),
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
        settlement: Settlement | None = None,
        job: AcceptedJob | None = None,
    ) -> bool:
        rules.check_open(record)
        rules.check_person(
            state, confirmed_by, settlement,
            settles_at_ms=settles_at_ms, extra_effect_ids=extra_effect_ids or None, result=result, job=job,
        )  # fmt: skip
        with self._transaction() as connection:
            now = self._now(connection)
            stored, target_key = self._stored(connection, record)
            if stored is None or rules.has_moved_on(stored, record):
                return False
            settles = stored.attempt.settles_at_ms
            if settles_at_ms is not None:
                settles = max(settles, rules.moved(settles_at_ms, now_ms, now))
            effective_job = stored.job if stored.job is not None else job
            ended = replace(
                stored,
                state=state,
                attempt=replace(stored.attempt, settles_at_ms=settles),
                effect_id=effect_id,
                extra_effect_ids=extra_effect_ids,
                result=result,
                confirmed_by=confirmed_by,
                finished_at_ms=now,
                job=effective_job,
            )
            if settlement is not None:
                ended = rules.add_settlement(ended, settlement, now)
            if state is ActionState.FAILED and settlement is None:
                rules.check_may_run_again(stored)
            holders = self._read(
                connection,
                f"{_TARGET} AND effect_id = ?",
                (record.org_id, record.project_id, target_key, effect_id),
            )
            if effective_job is not None:
                ended = self._mark_shared(connection, ended, effective_job)
            slots = rules.give_effect(ended, holders)
            for slot in slots:
                self._save(connection, slot, target_key)
            return bool(slots)

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        with self._transaction(write=False) as connection:
            return self._slots(connection, org_id, project_id, action_key)

    def in_doubt(self) -> list[tuple[ActionRecord, int]]:
        """The writes of all projects in this file that a person can settle, and for how many milliseconds
        each has been in doubt. The oldest first."""
        with self._transaction() as connection:
            now = self._now(connection)
            maybe = 'record LIKE \'%"state":"claimed"%\' OR record LIKE \'%"state":"uncertain"%\''
            found = [r for r in self._read(connection, maybe, ()) if r.state in rules.IN_DOUBT]
        over = [(r, now - (r.finished_at_ms or r.attempt.at_ms)) for r in found if r.attempt.over_at_ms <= now]
        return sorted(over, key=lambda item: -item[1])

    # --- The clock ---

    def _steady(self) -> int:
        return _steady_ms() if self._clock is None else int(self._clock() * 1000)

    def _now(self, connection: sqlite3.Connection) -> int:
        """The time of this store. It starts as the time of day, and then follows the steady clock, which
        all processes of the machine share and nobody can set. So it can never say that more time has
        passed than really has. It says less when the machine slept or was started again."""
        steady = self._steady()
        offset, last = connection.execute("SELECT offset_ms, last_ms FROM clock").fetchone()
        now = offset + steady
        if now < last:  # the machine was started again, and its steady clock with it
            now = last
            connection.execute("UPDATE clock SET offset_ms = ?", (now - steady,))
        return int(now)

    # --- Rows ---

    def _slots(self, connection: sqlite3.Connection, *key: str) -> tuple[ActionRecord, ...]:
        slots = self._read(connection, _ACTION, key)
        if [record.slot for record in slots] != list(range(1, len(slots) + 1)):
            raise self._damaged("a slot of an action is missing")
        return slots

    def _read(
        self, connection: sqlite3.Connection, where: str, values: tuple[str | int | None, ...]
    ) -> tuple[ActionRecord, ...]:
        query = f"SELECT org_id, project_id, action_key, slot, record FROM slots WHERE {where} ORDER BY action_key, slot"
        out = []
        for *place, text in connection.execute(query, values):
            try:
                record = ActionRecord.from_dict(json.loads(text))
            except (ValueError, ContractError) as exc:
                raise self._damaged("a record cannot be read") from exc
            if _place(record) != tuple(place):
                raise self._damaged("a record is in the wrong place")
            out.append(record)
        return tuple(out)

    def _others(
        self, connection: sqlite3.Connection, record: ActionRecord, target_key: str
    ) -> tuple[ActionRecord, ...]:
        scope = (record.org_id, record.project_id)
        others = {_place(other): other for other in self._read(connection, _TARGET, (*scope, target_key))}
        if (total := record.attempt.total) is not None and total.key:
            since = "org_id = ? AND project_id = ? AND settles_at_ms >= ?"
            scope_since = (*scope, total.at_ms - total.settle_ms)
            on_it = self._read(connection, f"{since} AND total_key IN (?, '')", (*scope_since, total.key))
            silent = self._read(connection, f"{since} AND total_key IS NULL", scope_since)
            on_it += tuple(other for other in silent if other.tool == record.tool)
            others |= {_place(other): other for other in on_it}
        others.pop(_place(record), None)
        return tuple(others[place] for place in sorted(others))

    def _mark_shared(self, connection: sqlite3.Connection, record: ActionRecord, job: AcceptedJob) -> ActionRecord:
        """A status lookup has no identity fields. Its id must distinguish orders as well as tickets."""
        where = f"""
            org_id = ? AND project_id = ? AND json_valid(record) AND json_extract(record, '$.tool') = ?
            AND {_JOB_ID} = ? AND NOT (action_key = ? AND slot = ?)
        """
        values = (record.org_id, record.project_id, record.tool, job.job_id, record.action_key, record.slot)
        others = self._read(connection, where, values)
        if not others:
            return record
        for other in others:
            if other.job is not None and not other.job.shared:
                _, target = self._stored(connection, other)
                self._save(connection, replace(other, job=replace(other.job, shared=True)), target)
        return replace(record, job=replace(job, shared=True))

    def _stored(
        self, connection: sqlite3.Connection, record: ActionRecord
    ) -> tuple[ActionRecord | None, str]:
        """The slot as it is now, and its target key."""
        where, values = f"{_ACTION} AND slot = ?", _place(record)
        stored = self._read(connection, where, values)
        if not stored:
            return None, ""
        row = connection.execute(f"SELECT target_key FROM slots WHERE {where}", values).fetchone()
        return stored[0], str(row[0])

    def _save(self, connection: sqlite3.Connection, record: ActionRecord, target_key: str) -> None:
        attempt, text = record.attempt, canonical_json(record.to_dict())
        total_key = None if attempt.total is None else attempt.total.key
        row = (*_place(record), target_key, record.effect_id, text, total_key, attempt.settles_at_ms)
        connection.execute("INSERT OR REPLACE INTO slots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
        latest = max(record.finished_at_ms or 0, attempt.at_ms, attempt.total.at_ms if attempt.total else 0)
        connection.execute("UPDATE clock SET last_ms = max(last_ms, ?)", (latest,))

    # --- The file ---

    @contextmanager
    def _transaction(self, write: bool = True) -> Iterator[sqlite3.Connection]:
        own = self._own
        if own.pid != os.getpid():
            # Closing the connection of the parent could remove a journal that the parent needs.
            self._parents.append(own)
            own = self._own = _Connection()
        with own.lock:
            try:
                if self._identity() != self._file:
                    raise ActionStoreError(
                        f"the action store {self._path} was replaced while it was in use. Its claims are lost to "
                        "this process: put the file back, or stop all agents before you start with a new one"
                    )
                connection = own.sqlite = own.sqlite or self._connect("rw")
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield connection
                connection.execute("COMMIT")
            except BaseException as exc:
                # A new connection has no half-done transaction, whatever went wrong with this one.
                self._disconnect(own)
                if isinstance(exc, sqlite3.Error):
                    raise self._explained(exc) from exc
                if isinstance(exc, OSError):
                    raise ActionStoreError(f"the action store {self._path} is gone: {exc.strerror}") from exc
                raise

    def _identity(self) -> tuple[int, int]:
        file = os.stat(self._path)
        return file.st_dev, file.st_ino

    def _connect(self, mode: str) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self._path.as_uri()}?mode={mode}",
            uri=True,
            timeout=self._busy_seconds,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            connection.execute("PRAGMA synchronous = EXTRA")
            connection.execute("PRAGMA fullfsync = ON")  # macOS flushes the disk only when asked like this
            connection.execute("PRAGMA cell_size_check = ON")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    @staticmethod
    def _disconnect(own: _Connection) -> None:
        connection, own.sqlite = own.sqlite, None
        if connection is not None:
            with suppress(sqlite3.Error):
                connection.rollback()
            with suppress(sqlite3.Error):
                connection.close()

    def _prepare(self, connection: sqlite3.Connection) -> None:
        def one(query: str) -> object:
            return connection.execute(query).fetchone()[0]

        found = one("PRAGMA application_id"), one("PRAGMA user_version")
        if found == (0, 0) and one("SELECT count(*) FROM sqlite_master") == 0:
            # Results can hold customer data, so only this user may read the file.
            os.chmod(self._path, 0o600)
            for statement in _CREATE:
                connection.execute(statement)
            wall = int(time.time() * 1000)
            connection.execute("INSERT INTO clock VALUES (?, ?)", (wall - self._steady(), wall))
        elif found[0] != APPLICATION_ID:
            raise ActionStoreError(f"{self._path} is not an action store. Give the store a file of its own")
        elif found[1] not in (1, SCHEMA_VERSION):
            raise ActionStoreError(
                f"the action store {self._path} has schema version {found[1]}, and this PlotArmor reads "
                f"{SCHEMA_VERSION}. Use the PlotArmor version that wrote it"
            )
        elif (problem := one("PRAGMA integrity_check(1)")) != "ok":
            raise self._damaged(str(problem))
        elif found[1] == 1:
            connection.create_function("settles_at", 1, lambda text: json.loads(text)["attempt"]["settles_at_ms"])
            for statement in _FROM_1:
                connection.execute(statement)

        connection.execute(
            f"CREATE INDEX IF NOT EXISTS slots_by_job ON slots (org_id, project_id, {_JOB_ID}) "
            f"WHERE json_valid(record) AND {_JOB_ID} IS NOT NULL"
        )

    def _damaged(self, what: str) -> ActionStoreError:
        return ActionStoreError(
            f"the action store {self._path} is damaged: {what}. Stop the agents and restore the file. Without it "
            "nobody knows which writes were made"
        )

    def _explained(self, exc: sqlite3.Error) -> ActionStoreError:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return ActionStoreError(
                f"the action store {self._path} stayed locked for {self._busy_seconds:g} seconds"
            )
        if code == sqlite3.SQLITE_FULL:
            return ActionStoreError(f"the disk of the action store {self._path} is full. Make room")
        if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return self._damaged(str(exc))
        if code == sqlite3.SQLITE_CANTOPEN:
            return ActionStoreError(
                f"cannot open the action store {self._path}. Check the folder and its rights"
            )
        return ActionStoreError(f"the action store {self._path} failed: {exc}")


def _place(record: ActionRecord) -> tuple[str, str, str, int]:
    return record.org_id, record.project_id, record.action_key, record.slot


def _steady_ms() -> int:
    """All processes of a machine see the same clock, and nobody can set it."""
    return int(time.monotonic() * 1000)
