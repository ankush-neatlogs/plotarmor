"""Events in Postgres. An event is stored once, by run and seq, however often it is sent."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from plotarmor.canonical import canonical_json
from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict
from plotarmor.schema import Event, sha256_of
from plotarmor.storage.database import Cursor, Database, StorageError

PAGE = 1_000


class _Snapshot:
    def __init__(self, cursor: Cursor) -> None:
        self._cursor = cursor

    def append(self, event: Event) -> None:
        raise StorageError("an event snapshot is read-only. Append to the event store instead")

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0, limit: int = PAGE) -> Sequence[Event]:
        self._cursor.execute(
            "SELECT seq, sha256, event FROM plotarmor.events WHERE org_id = %s AND project_id = %s AND run_id = %s "
            "AND seq > %s ORDER BY seq LIMIT %s",
            (org_id, project_id, run_id, after_seq, min(limit, PAGE)),
        )
        rows = self._cursor.fetchall()
        events = []
        for seq, sha256, text in rows:
            try:
                event = Event.from_dict(json.loads(text))
                if (event.org_id, event.project_id, event.run_id, event.seq) != (org_id, project_id, run_id, seq):
                    raise ValueError("wrong event identity")
                if event.digest() != sha256:
                    raise ValueError("wrong event digest")
            except ValueError as exc:
                raise StorageError("the event store is damaged. Check the database before use") from exc
            events.append(event)
        return events

    def latest_received_ms(self, org_id: str, project_id: str, run_ids: Sequence[str]) -> int | None:
        if not run_ids:
            return None
        self._cursor.execute(
            "SELECT floor(extract(epoch FROM max(received_at)) * 1000)::bigint "
            "FROM plotarmor.events WHERE org_id = %s AND project_id = %s AND run_id = ANY(%s)",
            (org_id, project_id, list(run_ids)),
        )
        row = self._cursor.fetchone()
        if row is None or row[0] is None:
            raise StorageError("the snapshot lacks the event arrival time. Check the event store before use")
        return int(row[0])

    def ingest_state(self, org_id: str, project_id: str, run_ids: Sequence[str]) -> dict[str, bool]:
        if not run_ids:
            return {}
        self._cursor.execute(
            "SELECT run_id, complete FROM plotarmor.run_ingest "
            "WHERE org_id = %s AND project_id = %s AND run_id = ANY(%s)",
            (org_id, project_id, list(run_ids)),
        )
        return {run_id: bool(complete) for run_id, complete in self._cursor.fetchall()}


class PostgresEventStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def append(self, event: Event) -> None:
        with self._database.project(event.org_id, event.project_id) as cursor:
            self._lock_run(cursor, event.org_id, event.project_id, event.run_id)
            self._reject_after_boundary(cursor, event.org_id, event.project_id, event.run_id, [event])
            if self._insert(cursor, event.org_id, event.project_id, event.run_id, [event]) == 0:
                raise ContractError("Event.seq", f"run {event.run_id!r} already has event {event.seq}")

    def add(
        self,
        org_id: str,
        project_id: str,
        run_id: str,
        events: Sequence[Event],
        *,
        complete: bool | None = None,
    ) -> int:
        """Store one run batch, and optionally mark its explicit ingest boundary, all or none.

        `complete` is None for a legacy client, False for an incomplete batch, and True for the
        final batch. A final boundary rejects new events but accepts an identical replay.
        """
        for event in events:
            if (event.org_id, event.project_id, event.run_id) != (org_id, project_id, run_id):
                raise ContractError("events", f"event {event.seq} belongs to another run or project")
        if len({event.seq for event in events}) != len(events):
            raise ContractError("events", "holds one seq twice")
        with self._database.project(org_id, project_id) as cursor:
            self._lock_run(cursor, org_id, project_id, run_id)
            self._reject_after_boundary(cursor, org_id, project_id, run_id, events)
            new = self._insert(cursor, org_id, project_id, run_id, events, same_is_fine=True)
            if complete is not None:
                cursor.execute(
                    "INSERT INTO plotarmor.run_ingest (org_id, project_id, run_id, complete) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (org_id, project_id, run_id) DO UPDATE SET complete = "
                    "plotarmor.run_ingest.complete OR EXCLUDED.complete",
                    (org_id, project_id, run_id, complete),
                )
        return new

    @contextmanager
    def snapshot(self, org_id: str, project_id: str) -> Iterator[_Snapshot]:
        with self._database.project(org_id, project_id, snapshot=True) as cursor:
            yield _Snapshot(cursor)

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0, limit: int = PAGE) -> Sequence[Event]:
        with self._database.project(org_id, project_id) as cursor:
            return _Snapshot(cursor).read(org_id, project_id, run_id, after_seq, limit)

    @staticmethod
    def _lock_run(cursor: Cursor, org_id: str, project_id: str, run_id: str) -> None:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_run_lock_number(org_id, project_id, run_id),))

    def _reject_after_boundary(
        self, cursor: Cursor, org_id: str, project_id: str, run_id: str, events: Sequence[Event]
    ) -> None:
        if not events:
            return
        cursor.execute(
            "SELECT complete FROM plotarmor.run_ingest WHERE org_id = %s AND project_id = %s AND run_id = %s",
            (org_id, project_id, run_id),
        )
        row = cursor.fetchone()
        if row is None or not row[0]:
            return
        cursor.execute(
            "SELECT seq FROM plotarmor.events WHERE org_id = %s AND project_id = %s AND run_id = %s "
            "AND seq = ANY(%s::bigint[])",
            (org_id, project_id, run_id, [event.seq for event in events]),
        )
        if len(cursor.fetchall()) != len(events):
            raise Conflict(f"run {run_id!r} has a final ingest boundary")

    def _insert(
        self,
        cursor: Cursor,
        org_id: str,
        project_id: str,
        run_id: str,
        events: Sequence[Event],
        same_is_fine: bool = False,
    ) -> int:
        if not events:
            return 0
        rows = [event.to_dict() for event in events]
        seqs, hashes = [event.seq for event in events], [sha256_of(row) for row in rows]
        cursor.execute(
            "INSERT INTO plotarmor.events (org_id, project_id, run_id, seq, sha256, event) "
            "SELECT %s, %s, %s, * FROM unnest(%s::bigint[], %s::text[], %s::text[]) "
            "ON CONFLICT (org_id, project_id, run_id, seq) DO NOTHING",
            (org_id, project_id, run_id, seqs, hashes, [canonical_json(row) for row in rows]),
        )
        new = cursor.rowcount
        if new < len(events) and same_is_fine:
            cursor.execute(
                "SELECT seq FROM plotarmor.events WHERE org_id = %s AND project_id = %s AND run_id = %s "
                "AND (seq, sha256) NOT IN (SELECT * FROM unnest(%s::bigint[], %s::text[])) "
                "AND seq = ANY(%s::bigint[]) ORDER BY seq LIMIT 1",
                (org_id, project_id, run_id, seqs, hashes, seqs),
            )
            other = cursor.fetchone()
            if other is not None:
                # Raising ends the transaction without a commit, so nothing of the batch is stored.
                raise Conflict(f"run {run_id!r} already has another event {other[0]}")
        return new


def _run_lock_number(org_id: str, project_id: str, run_id: str) -> int:
    digest = hashlib.sha256(canonical_json(["events", org_id, project_id, run_id]).encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)
