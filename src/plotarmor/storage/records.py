from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict, Page, RecordStore
from plotarmor.schema import Passport, Record, sha256_of
from plotarmor.storage.common import decode_cursor, decode_record, encode_cursor, jsonb, record_identity
from plotarmor.storage.database import Database


class PostgresRecordStore(RecordStore):
    """Store immutable computed records with one scoped exception for passports."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def put(self, org_id: str, project_id: str, record: Record) -> None:
        kind, record_id, final = record_identity(record)
        data = record.to_dict()
        with self.database.transaction(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT record, final, erased FROM plotarmor.records "
                "WHERE org_id = %s AND project_id = %s AND kind = %s AND record_id = %s FOR UPDATE",
                (org_id, project_id, kind, record_id),
            )
            existing = cursor.fetchone()
            if existing is None:
                cursor.execute(
                    "INSERT INTO plotarmor.records "
                    "(org_id, project_id, kind, record_id, record, final) VALUES (%s, %s, %s, %s, %s, %s)",
                    (org_id, project_id, kind, record_id, jsonb(data), final),
                )
                return
            old_data, old_final, erased = existing
            if not erased and old_data == data:
                return
            if kind == Passport.__name__ and not old_final and final and not erased:
                cursor.execute(
                    "UPDATE plotarmor.records SET record = %s, final = true, updated_at = clock_timestamp() "
                    "WHERE org_id = %s AND project_id = %s AND kind = %s AND record_id = %s",
                    (jsonb(data), org_id, project_id, kind, record_id),
                )
                return
            raise Conflict(f"{kind} {record_id} is already stored")

    def get(self, org_id: str, project_id: str, kind: type[Record], id: str) -> Record | None:
        with self.database.transaction(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT record FROM plotarmor.records WHERE org_id = %s AND project_id = %s "
                "AND kind = %s AND record_id = %s AND erased = false",
                (org_id, project_id, kind.__name__, id),
            )
            row = cursor.fetchone()
            return None if row is None else decode_record(kind.__name__, row[0])

    def list(
        self,
        org_id: str,
        project_id: str,
        kind: type[Record],
        *,
        where: Mapping[str, str] | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> Page:
        if not 1 <= limit <= 200:
            raise ContractError("limit", "must be from 1 to 200")
        values: list[Any] = [org_id, project_id, kind.__name__]
        clauses = ["org_id = %s", "project_id = %s", "kind = %s", "erased = false"]
        for field, value in (where or {}).items():
            if not field or not field.replace("_", "").isalnum():
                raise ContractError("where", "field names must be simple text")
            clauses.append("record->>%s = %s")
            values.extend((field, value))
        if cursor is not None:
            created_at, record_id = decode_cursor(cursor)
            clauses.append("(created_at, record_id) < (%s, %s)")
            values.extend((created_at, record_id))
        values.append(limit + 1)
        query = (
            "SELECT record, created_at, record_id FROM plotarmor.records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC, record_id DESC LIMIT %s"
        )
        with self.database.transaction(org_id, project_id) as db_cursor:
            db_cursor.execute(query, tuple(values))
            rows = db_cursor.fetchall()
        has_next = len(rows) > limit
        rows = rows[:limit]
        records = tuple(decode_record(kind.__name__, row[0]) for row in rows)
        next_cursor = encode_cursor(rows[-1][1], rows[-1][2]) if has_next else None
        return Page(records, next_cursor)

    def erase_run(self, org_id: str, project_id: str, run_id: str) -> int:
        with self.database.transaction(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT kind, record_id, record FROM plotarmor.records "
                "WHERE org_id = %s AND project_id = %s AND record->>'run_id' = %s AND erased = false FOR UPDATE",
                (org_id, project_id, run_id),
            )
            rows = cursor.fetchall()
            for kind, record_id, record in rows:
                cursor.execute(
                    "UPDATE plotarmor.records SET record = %s, erased = true, updated_at = clock_timestamp() "
                    "WHERE org_id = %s AND project_id = %s AND kind = %s AND record_id = %s",
                    (jsonb({"erased": True, "record_sha256": sha256_of(record)}),
                     org_id, project_id, kind, record_id),
                )
            return len(rows)
