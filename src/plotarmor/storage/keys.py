"""API keys. A key is shown once, when it is made, and only its SHA-256 is stored.

A key is 32 random bytes, so a plain hash cannot be turned back into it, and no slow hash is needed.
The project of a request comes from its key and from nothing else.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass

from plotarmor.storage.audit import add_audit, record_hash
from plotarmor.storage.database import Database

SCOPES = ("ingest", "read", "settle", "assess", "admin")
PREFIX = "pa_"


@dataclass(frozen=True, slots=True)
class Principal:
    """Whom a key speaks for. With the scope `settle`, `label` is the name of the person."""

    org_id: str
    project_id: str
    key_id: str
    scopes: frozenset[str]
    label: str = ""


def sha256_of_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()


def create_key(
    database: Database, org_id: str, project_id: str, scopes: Iterable[str], label: str = ""
) -> tuple[str, Principal]:
    """Make a key for a project, and with it the project if this is its first. The key itself is
    returned here and can never be read again."""
    scopes = frozenset(scopes)
    if not scopes or not scopes <= set(SCOPES):
        raise ValueError(f"a key needs at least one of the scopes {', '.join(SCOPES)}")
    if not org_id.strip() or not project_id.strip():
        raise ValueError("a key needs an organization and a project")
    label = label.strip()
    if "settle" in scopes and not label:
        raise ValueError("a key with the scope settle needs a label: the name of the person who decides with it")
    key_id = f"key-{secrets.token_hex(6)}"
    key = f"{PREFIX}{secrets.token_urlsafe(32)}"
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "INSERT INTO plotarmor.api_keys (org_id, project_id, key_id, key_sha256, scopes, label) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (org_id, project_id, key_id, sha256_of_key(key), sorted(scopes), label),
        )
        add_audit(
            cursor,
            org_id,
            project_id,
            actor_key_id="service",
            action="api_key.created",
            subject_kind="api_key",
            subject_id=key_id,
            reason="created",
            after_sha256=record_hash({"key_id": key_id, "scopes": sorted(scopes), "label": label}),
        )
    return key, Principal(org_id, project_id, key_id, scopes, label)


def find_key(database: Database, key: str) -> Principal | None:
    """Whom the key speaks for. None if nobody has it, or if it was revoked or has expired."""
    wanted = sha256_of_key(key)
    with database.key(wanted) as cursor:
        cursor.execute(
            "SELECT org_id, project_id, key_id, scopes, label FROM plotarmor.api_keys WHERE key_sha256 = %s "
            "AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())",
            (wanted,),
        )
        rows = cursor.fetchall()
    if len(rows) != 1:  # two projects with one key cannot happen. If it does, it speaks for neither
        return None
    org_id, project_id, key_id, scopes, label = rows[0]
    return Principal(org_id, project_id, key_id, frozenset(scopes), label)


def count_keys(database: Database, org_id: str, project_id: str) -> int:
    """How many keys of the project can still be used."""
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "SELECT count(*) FROM plotarmor.api_keys WHERE org_id = %s AND project_id = %s "
            "AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())",
            (org_id, project_id),
        )
        row = cursor.fetchone()
    return int(row[0]) if row else 0


def revoke_key(
    database: Database,
    org_id: str,
    project_id: str,
    key_id: str,
    *,
    actor_key_id: str = "service",
    actor_label: str = "",
    reason: str = "revoked",
) -> bool:
    """Revoke one key and append the audit event in the same transaction."""
    if actor_key_id == key_id:
        raise ValueError("Use another admin key to revoke this key.")
    if not reason.strip():
        raise ValueError("a revocation needs a reason")
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "SELECT scopes, label, revoked_at, expires_at FROM plotarmor.api_keys "
            "WHERE org_id = %s AND project_id = %s AND key_id = %s FOR UPDATE",
            (org_id, project_id, key_id),
        )
        row = cursor.fetchone()
        before = None if row is None else {"key_id": key_id, "scopes": row[0], "label": row[1]}
        cursor.execute(
            "UPDATE plotarmor.api_keys SET revoked_at = clock_timestamp() "
            "WHERE org_id = %s AND project_id = %s AND key_id = %s AND revoked_at IS NULL",
            (org_id, project_id, key_id),
        )
        changed = cursor.rowcount == 1
        after = None if not changed or before is None else {**before, "revoked": True}
        add_audit(
            cursor,
            org_id,
            project_id,
            actor_key_id=actor_key_id,
            actor_label=actor_label,
            action="api_key.revoked",
            subject_kind="api_key",
            subject_id=key_id,
            reason=reason,
            before_sha256=record_hash(before),
            after_sha256=record_hash(after),
        )
        return changed
