"""Trusted certificate signing keys for one project."""

from __future__ import annotations

from plotarmor.certificate.keys import KeyList, PublicKey
from plotarmor.storage.database import Database


def store_keys(database: Database, org_id: str, project_id: str, keys: KeyList) -> None:
    with database.project(org_id, project_id) as cursor:
        for key in keys.keys:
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


def read_keys(database: Database, org_id: str, project_id: str) -> KeyList:
    with database.project(org_id, project_id) as cursor:
        cursor.execute(
            "SELECT key_id, public_key, withdrawn_at_ms, withdrawn_because "
            "FROM plotarmor.certificate_keys WHERE org_id = %s AND project_id = %s ORDER BY key_id",
            (org_id, project_id),
        )
        return KeyList(
            tuple(PublicKey(key_id, public_key, withdrawn_at_ms, reason) for key_id, public_key, withdrawn_at_ms, reason in cursor.fetchall())
        )
