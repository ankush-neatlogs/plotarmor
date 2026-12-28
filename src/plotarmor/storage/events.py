"""Events in Postgres. An event is stored once, by run and seq, however often it is sent."""

from __future__ import annotations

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


class PostgresEventStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def append(self, event: Event) -> None:
        if self._insert(event.org_id, event.project_id, event.run_id, [event]) == 0:
            raise ContractError("Event.seq", f"run {event.run_id!r} already has event {event.seq}")

    def add(self, org_id: str, project_id: str, run_id: str, events: Sequence[Event]) -> int:
        """Store the events of one run that are not stored yet, all or none, and return how many were
        new. An event that is sent again changes nothing. Raises Conflict if another event is stored
        under one of the numbers, and ContractError if an event is not of this run."""
        for event in events:
            if (event.org_id, event.project_id, event.run_id) != (org_id, project_id, run_id):
                raise ContractError("events", f"event {event.seq} belongs to another run or project")
        if len({event.seq for event in events}) != len(events):
            raise ContractError("events", "holds one seq twice")
        return self._insert(org_id, project_id, run_id, events, same_is_fine=True)

    @contextmanager
    def snapshot(self, org_id: str, project_id: str) -> Iterator[_Snapshot]:
        with self._database.project(org_id, project_id, snapshot=True) as cursor:
            yield _Snapshot(cursor)

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0, limit: int = PAGE) -> Sequence[Event]:
        with self._database.project(org_id, project_id) as cursor:
            return _Snapshot(cursor).read(org_id, project_id, run_id, after_seq, limit)

    def _insert(
        self, org_id: str, project_id: str, run_id: str, events: Sequence[Event], same_is_fine: bool = False
    ) -> int:
        if not events:
            return 0
        rows = [event.to_dict() for event in events]
        seqs, hashes = [event.seq for event in events], [sha256_of(row) for row in rows]
        with self._database.project(org_id, project_id) as cursor:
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
