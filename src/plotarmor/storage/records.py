"""The RecordStore in Postgres: everything that is computed from events, and what people upload."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any, TypeVar

from plotarmor.canonical import canonical_json
from plotarmor.contract import ContractError, RunResult
from plotarmor.interfaces import Conflict, Page, check_scope
from plotarmor.schema import Passport, PriceTable, Record, Scenario, UnverifiedCertificate, sha256_of
from plotarmor.storage.database import Database, StorageError

R = TypeVar("R", bound="Record | RunResult")
MOST = 200
_SCOPE = ("org_id", "project_id")


def record_id(record: Record | RunResult) -> str:
    """The first `..._id` field that is not a scope. A price table and a scenario use their digest."""
    if isinstance(record, (PriceTable, Scenario)):
        return record.digest()
    if isinstance(record, UnverifiedCertificate):
        record = record.read_unverified()
    data = record.to_dict()
    found = next((value for name, value in data.items() if name.endswith("_id") and name not in _SCOPE), None)
    if not isinstance(found, str) or not found:
        raise ContractError(type(record).__name__, "has no id to store it under")
    return found


def fields_of(record: Record | RunResult) -> dict[str, str]:
    """What a list can be filtered by: the plain values of the record and of the records in it, by
    path and as text, as in `agent.name`. A signed certificate is also listed by what it says."""
    data = record.to_dict()
    if isinstance(record, UnverifiedCertificate):
        data = {**record.read_unverified().to_dict(), **data}
    out: dict[str, str] = {}
    for name, value in data.items():
        for path, plain in [(name, value), *((f"{name}.{k}", v) for k, v in _items(value))]:
            text = _text(plain)
            if text is not None:
                out[path] = text
    return out


def _items(value: Any) -> Any:
    return value.items() if isinstance(value, dict) else ()


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    # jsonb cannot hold the character zero, and nobody filters by a long text.
    if isinstance(value, str) and len(value) <= 256 and "\x00" not in value:
        return value
    return None


def _record(org_id: str, project_id: str, kind: type[R], id: str, sha256: str, text: str) -> R:
    try:
        record = kind.from_dict(json.loads(text))
        check_scope(org_id, project_id, record)
        if record_id(record) != id or sha256_of(record.to_dict()) != sha256:
            raise ValueError("wrong identity or digest")
    except ValueError as exc:
        raise StorageError("the record store is damaged. Check the database before use") from exc
    return record  # type: ignore[return-value]


class PostgresRecordStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def put(self, org_id: str, project_id: str, record: Record | RunResult) -> None:
        check_scope(org_id, project_id, record)
        kind, id, data = type(record).__name__, record_id(record), record.to_dict()
        sha256, final = sha256_of(data), bool(data.get("final", True))
        run_id = data.get("run_id") if isinstance(data.get("run_id"), str) else None
        place = (org_id, project_id, kind, id)
        with self._database.project(org_id, project_id) as cursor:
            cursor.execute(
                "INSERT INTO plotarmor.records "
                "(org_id, project_id, kind, record_id, run_id, final, sha256, fields, record) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
                "ON CONFLICT (org_id, project_id, kind, record_id) DO NOTHING",
                (*place, run_id, final, sha256, json.dumps(fields_of(record)), canonical_json(data)),
            )
            if cursor.rowcount == 1:
                return
            cursor.execute(
                "SELECT sha256, final FROM plotarmor.records "
                "WHERE org_id = %s AND project_id = %s AND kind = %s AND record_id = %s FOR UPDATE",
                place,
            )
            stored = cursor.fetchone()
            if stored is not None and stored[0] == sha256:
                return
            if not (isinstance(record, Passport) and final and stored is not None and not stored[1]):
                raise Conflict(f"another {kind} is stored as {id!r}")
            cursor.execute(
                "UPDATE plotarmor.records SET final = true, sha256 = %s, fields = %s::jsonb, record = %s, "
                "stored_at = clock_timestamp() "
                "WHERE org_id = %s AND project_id = %s AND kind = %s AND record_id = %s",
                (sha256, json.dumps(fields_of(record)), canonical_json(data), *place),
            )

    def get(self, org_id: str, project_id: str, kind: type[R], id: str) -> R | None:
        with self._database.project(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT sha256, record FROM plotarmor.records "
                "WHERE org_id = %s AND project_id = %s AND kind = %s AND record_id = %s",
                (org_id, project_id, kind.__name__, id),
            )
            row = cursor.fetchone()
        return None if row is None else _record(org_id, project_id, kind, id, *row)

    def list(
        self,
        org_id: str,
        project_id: str,
        kind: type[Record] | type[RunResult],
        *,
        where: Mapping[str, str] | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> Page:
        if limit < 1:
            raise ContractError("limit", "must be at least 1")
        limit, before = min(limit, MOST), _position(cursor)
        with self._database.project(org_id, project_id) as db:
            db.execute(
                "SELECT position, record_id, sha256, record FROM plotarmor.records "
                "WHERE org_id = %s AND project_id = %s AND kind = %s AND fields @> %s::jsonb "
                "AND (%s::bigint IS NULL OR position < %s) ORDER BY position DESC LIMIT %s",
                (org_id, project_id, kind.__name__, json.dumps(dict(where or {})), before, before, limit + 1),
            )
            rows = db.fetchall()
        records = tuple(_record(org_id, project_id, kind, *row[1:]) for row in rows[:limit])
        return Page(records, _cursor(rows[limit - 1][0]) if len(rows) > limit else None)


def _cursor(position: int) -> str:
    return base64.urlsafe_b64encode(f"before-{position}".encode()).decode().rstrip("=")


def _position(cursor: str | None) -> int | None:
    if cursor is None:
        return None
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        kind, _, number = text.partition("-")
        if kind != "before" or not number.isascii() or not number.isdigit():
            raise ValueError(text)
        return int(number)
    except ValueError as exc:  # also what base64 and decode raise
        raise ContractError("cursor", "is not valid. Start again from the first page") from exc
