"""Trusted certificate signing keys for one project."""

from __future__ import annotations

from plotarmor.certificate.keys import KeyList, PublicKey
from plotarmor.interfaces import Conflict
from plotarmor.storage.audit import add_audit, record_hash
from plotarmor.storage.database import Database


def store_keys(
    database: Database,
    org_id: str,
    project_id: str,
    keys: KeyList,
    *,
    actor_key_id: str,
    actor_label: str = "",
    reason: str,
) -> None:
    """Replace trusted keys and audit each change in the same transaction."""
    if not reason.strip():
        raise ValueError("a key change needs a reason")
    blocked: str | None = None
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "SELECT key_id, public_key, withdrawn_at_ms, withdrawn_because "
            "FROM plotarmor.certificate_keys WHERE org_id = %s AND project_id = %s FOR UPDATE",
            (org_id, project_id),
        )
        existing = {
            key_id: (public_key, withdrawn_at_ms, withdrawn_because)
            for key_id, public_key, withdrawn_at_ms, withdrawn_because in cursor.fetchall()
        }
        wanted = {key.key_id: key for key in keys.keys}
        for key_id, key in wanted.items():
            old = existing.get(key_id)
            new = (key.public_key, key.withdrawn_at_ms, key.withdrawn_because)
            if old is not None and old[1] is not None and old != new:
                blocked = key_id
                add_audit(
                    cursor,
                    org_id,
                    project_id,
                    actor_key_id=actor_key_id,
                    actor_label=actor_label,
                    action="certificate_key.reactivation_refused",
                    subject_kind="certificate_key",
                    subject_id=key_id,
                    reason=reason,
                    before_sha256=record_hash(_key_data(key_id, old)),
                    after_sha256=record_hash(_key_data(key_id, new)),
                )
                break
        if blocked is None:
            for key_id, key in wanted.items():
                old = existing.pop(key_id, None)
                new = (key.public_key, key.withdrawn_at_ms, key.withdrawn_because)
                if old == new:
                    continue
                cursor.execute(
                    "INSERT INTO plotarmor.certificate_keys "
                    "(org_id, project_id, key_id, public_key, withdrawn_at_ms, withdrawn_because) "
                    "VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (org_id, project_id, key_id) DO UPDATE SET public_key = EXCLUDED.public_key, "
                    "withdrawn_at_ms = EXCLUDED.withdrawn_at_ms, withdrawn_because = EXCLUDED.withdrawn_because",
                    (
                        org_id,
                        project_id,
                        key.key_id,
                        key.public_key,
                        key.withdrawn_at_ms,
                        key.withdrawn_because,
                    ),
                )
                add_audit(
                    cursor,
                    org_id,
                    project_id,
                    actor_key_id=actor_key_id,
                    actor_label=actor_label,
                    action="certificate_key.withdrawn" if key.withdrawn_at_ms is not None else "certificate_key.changed",
                    subject_kind="certificate_key",
                    subject_id=key.key_id,
                    reason=reason,
                    before_sha256=record_hash(_key_data(key_id, old)),
                    after_sha256=record_hash(_key_data(key.key_id, new)),
                )
            for key_id, old in existing.items():
                public_key, withdrawn_at_ms, withdrawn_because = old
                if withdrawn_at_ms is not None:
                    continue
                cursor.execute(
                    "UPDATE plotarmor.certificate_keys SET withdrawn_at_ms = floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint, "
                    "withdrawn_because = %s WHERE org_id = %s AND project_id = %s AND key_id = %s "
                    "RETURNING withdrawn_at_ms",
                    (reason.strip(), org_id, project_id, key_id),
                )
                row = cursor.fetchone()
                assert row is not None
                withdrawn_at_ms = row[0]
                after = (public_key, withdrawn_at_ms, reason.strip())
                add_audit(
                    cursor,
                    org_id,
                    project_id,
                    actor_key_id=actor_key_id,
                    actor_label=actor_label,
                    action="certificate_key.withdrawn",
                    subject_kind="certificate_key",
                    subject_id=key_id,
                    reason=reason,
                    before_sha256=record_hash(_key_data(key_id, old)),
                    after_sha256=record_hash(_key_data(key_id, after)),
                )
    if blocked is not None:
        raise Conflict(f"The signing key {blocked} is withdrawn. Make a new key.")


def _key_data(key_id: str, values: tuple[object, ...] | None) -> dict[str, object] | None:
    if values is None:
        return None
    public_key, withdrawn_at_ms, withdrawn_because = values
    return {
        "key_id": key_id,
        "public_key": public_key,
        "withdrawn_at_ms": withdrawn_at_ms,
        "withdrawn_because": withdrawn_because,
    }


def read_keys(database: Database, org_id: str, project_id: str) -> KeyList:
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "SELECT key_id, public_key, withdrawn_at_ms, withdrawn_because "
            "FROM plotarmor.certificate_keys WHERE org_id = %s AND project_id = %s ORDER BY key_id",
            (org_id, project_id),
        )
        return KeyList(
            tuple(
                PublicKey(key_id, public_key, withdrawn_at_ms, reason)
                for key_id, public_key, withdrawn_at_ms, reason in cursor.fetchall()
            )
        )
