from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.interfaces import EventStore
from plotarmor.schema import Event
from plotarmor.storage.common import jsonb, redact_payloads
from plotarmor.storage.database import Database


class PostgresEventStore(EventStore):
    """Store append-only events and keep duplicate batches harmless."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def append(self, event: Event) -> None:
        with self.database.transaction(event.org_id, event.project_id) as cursor:
            self.database.tenant_lock(cursor, event.org_id, event.project_id, f"event:{event.run_id}:{event.seq}")
            digest = event.digest()
            cursor.execute(
                "SELECT event_sha256 FROM plotarmor.event_keys "
                "WHERE org_id = %s AND project_id = %s AND run_id = %s AND seq = %s",
                (event.org_id, event.project_id, event.run_id, event.seq),
            )
            existing = cursor.fetchone()
            if existing is not None:
                raise ContractError("seq", "the run already has an event at this sequence")
            cursor.execute(
                "INSERT INTO plotarmor.event_keys(org_id, project_id, run_id, seq, event_sha256) "
                "VALUES (%s, %s, %s, %s, %s)",
                (event.org_id, event.project_id, event.run_id, event.seq, digest),
            )
            self._insert_event(cursor, event)

    def append_batch(self, events: Sequence[Event]) -> int:
        if not events:
            return 0
        first = events[0]
        if any(
            (event.org_id, event.project_id, event.run_id)
            != (first.org_id, first.project_id, first.run_id)
            for event in events
        ):
            raise ContractError("events", "a batch must contain one tenant and run")
        with self.database.transaction(first.org_id, first.project_id) as cursor:
            self.database.tenant_lock(cursor, first.org_id, first.project_id, f"batch:{first.run_id}")
            inserted = 0
            for event in events:
                digest = event.digest()
                cursor.execute(
                    "SELECT event_sha256 FROM plotarmor.event_keys "
                    "WHERE org_id = %s AND project_id = %s AND run_id = %s AND seq = %s",
                    (event.org_id, event.project_id, event.run_id, event.seq),
                )
                existing = cursor.fetchone()
                if existing is not None:
                    if str(existing[0]) != digest:
                        raise ContractError("seq", "the batch conflicts with a stored event")
                    continue
                cursor.execute(
                    "INSERT INTO plotarmor.event_keys(org_id, project_id, run_id, seq, event_sha256) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (event.org_id, event.project_id, event.run_id, event.seq, digest),
                )
                self._insert_event(cursor, event)
                inserted += 1
            return inserted

    @staticmethod
    def _insert_event(cursor: Any, event: Event) -> None:
        cursor.execute(
            "INSERT INTO plotarmor.events "
            "(org_id, project_id, run_id, seq, at_ms, occurred_at, event) "
            "VALUES (%s, %s, %s, %s, %s, to_timestamp(%s / 1000.0), %s)",
            (
                event.org_id,
                event.project_id,
                event.run_id,
                event.seq,
                event.at_ms,
                event.at_ms,
                jsonb(event.to_dict()),
            ),
        )

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        if after_seq < 0:
            raise ContractError("after_seq", "must not be negative")
        with self.database.transaction(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT event FROM plotarmor.events WHERE org_id = %s AND project_id = %s "
                "AND run_id = %s AND seq > %s ORDER BY seq LIMIT 1000",
                (org_id, project_id, run_id, after_seq),
            )
            return tuple(Event.from_dict(row[0]) for row in cursor.fetchall())

    def erase_run(self, org_id: str, project_id: str, run_id: str) -> int:
        with self.database.transaction(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT seq, event FROM plotarmor.events WHERE org_id = %s AND project_id = %s "
                "AND run_id = %s FOR UPDATE",
                (org_id, project_id, run_id),
            )
            rows = cursor.fetchall()
            for seq, event in rows:
                cursor.execute(
                    "UPDATE plotarmor.events SET event = %s, redacted = true "
                    "WHERE org_id = %s AND project_id = %s AND run_id = %s AND seq = %s",
                    (jsonb(redact_payloads(event)), org_id, project_id, run_id, seq),
                )
            return len(rows)
