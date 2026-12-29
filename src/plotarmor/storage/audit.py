"""Append-only audit records for service changes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.schema import sha256_of
from plotarmor.storage.database import Cursor, Database


def record_hash(value: Mapping[str, Any] | None) -> str | None:
    return None if value is None else sha256_of(dict(value))


def add_audit(
    cursor: Cursor,
    org_id: str,
    project_id: str,
    *,
    actor_key_id: str,
    actor_label: str = "",
    action: str,
    subject_kind: str,
    subject_id: str,
    reason: str,
    before_sha256: str | None = None,
    after_sha256: str | None = None,
) -> None:
    """Append one event inside the caller's transaction."""
    if not reason.strip():
        raise ValueError("an audit event needs a reason")
    cursor.execute(
        "INSERT INTO plotarmor.audit_events "
        "(org_id, project_id, actor_key_id, actor_label, action, subject_kind, subject_id, reason, "
        "before_sha256, after_sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            org_id,
            project_id,
            actor_key_id,
            actor_label,
            action,
            subject_kind,
            subject_id,
            reason.strip(),
            before_sha256,
            after_sha256,
        ),
    )


def list_audit(database: Database, org_id: str, project_id: str, limit: int = 200) -> list[dict[str, Any]]:
    """Read audit events newest first. The service does not expose this as evidence."""
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "SELECT audit_id, at_ms, actor_key_id, actor_label, action, subject_kind, subject_id, reason, "
            "before_sha256, after_sha256 FROM plotarmor.audit_events "
            "WHERE org_id = %s AND project_id = %s ORDER BY audit_id DESC LIMIT %s",
            (org_id, project_id, min(max(limit, 1), 200)),
        )
        return [
            {
                "audit_id": row[0],
                "at_ms": row[1],
                "actor": {"key_id": row[2], "label": row[3]},
                "action": row[4],
                "subject": {"kind": row[5], "id": row[6]},
                "reason": row[7],
                "before_sha256": row[8],
                "after_sha256": row[9],
            }
            for row in cursor.fetchall()
        ]
