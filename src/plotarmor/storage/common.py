from __future__ import annotations

import base64
from datetime import datetime
import json
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.schema import PayloadState, Record, sha256_of


def jsonb(value: Any) -> Any:
    try:
        from psycopg.types.json import Jsonb
    except ImportError as exc:
        raise RuntimeError("PostgreSQL support needs the service extra") from exc
    return Jsonb(value)


def record_identity(record: Record) -> tuple[str, str, bool]:
    data = record.to_dict()
    kind = type(record).__name__
    record_id = next(
        (value for name, value in data.items() if name.endswith("_id") and name not in {"org_id", "project_id"}),
        None,
    )
    if not isinstance(record_id, str) or not record_id:
        record_id = record.digest()
    return kind, record_id, bool(data.get("final", True))


def decode_record(kind: str, data: dict[str, Any]) -> Record:
    from plotarmor import schema

    cls = getattr(schema, kind, None)
    if not isinstance(cls, type) or not issubclass(cls, Record):
        raise ContractError("kind", f"unknown record type {kind!r}")
    return cls.from_dict(data)


def encode_cursor(created_at: datetime, record_id: str) -> str:
    value = json.dumps(
        {"created_at": created_at.isoformat(), "record_id": record_id},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode())
        return datetime.fromisoformat(data["created_at"]), str(data["record_id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ContractError("cursor", "must be a valid page cursor") from exc


def redact_payloads(value: Any) -> Any:
    if isinstance(value, list):
        return [redact_payloads(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: redact_payloads(item) for key, item in value.items()}
    state = out.get("state")
    if state in {item.value for item in PayloadState} and "value" in out:
        original = out.get("value")
        if state == PayloadState.COMPLETE.value and original is not None:
            out["state"] = PayloadState.TOO_LARGE.value
            out["value"] = None
            out["removed"] = []
            out["sha256"] = sha256_of(original)
        elif state == PayloadState.REDACTED.value:
            out["value"] = None
        elif state == PayloadState.NOT_JSON.value:
            out["value"] = None
    return out
