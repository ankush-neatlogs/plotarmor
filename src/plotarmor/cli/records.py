"""Records as files in one directory, for one person on one machine.

    records/KIND/HASH.json    one record, named after the hash of its id
    events/HASH.jsonl         the events of one run

It follows `RecordStore`. Two processes should not write to one directory at the same time.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import fields
from pathlib import Path
from typing import Any

from plotarmor import schema
from plotarmor.contract import RunResult, canonical_json, loads
from plotarmor.interfaces import Conflict, Page, check_scope
from plotarmor.schema import ContractError, Event, Passport

KINDS: dict[str, Any] = {
    cls.__name__: cls
    for cls in (
        schema.ActionReceipt, schema.Assessment, schema.ClaimReceipt, schema.ClaimReport, schema.DriftReport,
        schema.OutcomeEconomics, Passport, schema.PriceTable, schema.ReceiptReport, schema.Revocation, RunResult,
        schema.Scenario, schema.ToolDef, schema.UnverifiedCertificate,
    )
}  # fmt: skip


class DirectoryRecords:
    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)

    def put(self, org_id: str, project_id: str, record: Any) -> None:
        check_scope(org_id, project_id, record)
        text, path = canonical_json(record.to_dict()), self._path(type(record), id_of(record))
        if path.exists():
            old = path.read_text(encoding="utf-8")
            opened = isinstance(record, Passport) and not loads(old)["final"]
            if old == text:
                return
            if not opened:
                raise Conflict(id_of(record))
        _write(path, text)

    def get(self, org_id: str, project_id: str, kind: Any, id: str) -> Any:
        """None also for a file that was changed so that it can no longer be read."""
        found = _read(self._path(kind, id), kind)
        try:
            if found is not None:
                check_scope(org_id, project_id, found)
        except ContractError:
            return None
        return found

    def revocation(self, org_id: str, project_id: str, assessment_id: str, certificate_id: str) -> Any:
        """The revocation of an assessment or its certificate, or None if this directory has none.

        `get` says None also for a file that it cannot read, and a caller would take that for "not revoked".
        So every file in the folder must be readable, whatever its name, and one that names this assessment
        must belong to it. Raises ContractError if that does not hold."""
        expected = self._path(schema.Revocation, assessment_id)
        folder = expected.parent
        if not os.path.lexists(folder):
            return None
        try:
            # Not glob(): it says nothing about a folder that it cannot read.
            paths = sorted(folder / name for name in os.listdir(folder) if name.endswith(".json"))
            found = {path: schema.Revocation.from_dict(loads(path.read_bytes())) for path in paths}
        except FileNotFoundError as exc:  # a link to a place that is not there
            raise ContractError("revocation", f"{exc.filename} leads nowhere") from exc
        mine = None
        for path, record in found.items():
            names_it = record.assessment_id == assessment_id or record.certificate_id == certificate_id
            if not names_it and path != expected:
                continue
            if (record.org_id, record.project_id, record.assessment_id) != (org_id, project_id, assessment_id):
                raise ContractError("revocation", "the stored record is about something else")
            mine = record
        return mine

    def has_file(self, kind: Any, id: str) -> bool:
        return self._path(kind, id).exists()

    def all(self, kind: Any) -> list[Any]:
        folder = self.directory / "records" / kind.__name__
        found = [_read(path, kind) for path in sorted(folder.glob("*.json"))]
        return [record for record in found if record is not None]

    def list(
        self, org_id: str, project_id: str, kind: Any, *, where: Mapping[str, str] | None = None,
        cursor: str | None = None, limit: int = 50,
    ) -> Page:  # fmt: skip
        found = [r for r in self.all(kind) if all(getattr(r, k) == v for k, v in (where or {}).items())]
        found.sort(key=lambda record: (_made_at(record), id_of(record)), reverse=True)
        start = int(cursor or 0)
        end = start + min(limit, 200)
        return Page(tuple(found[start:end]), str(end) if end < len(found) else None)

    def _path(self, kind: Any, id: str) -> Path:
        # An id can be any text, so it never becomes a file name itself.
        return self.directory / "records" / kind.__name__ / f"{hashlib.sha256(id.encode()).hexdigest()[:40]}.json"


class DirectoryEvents:
    """The events of whole runs, written once and read many times."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)
        self._read: dict[str, list[Event]] = {}

    def keep(self, events: Iterable[Event]) -> None:
        """All events of one run."""
        mine = list(events)
        lines = "".join(canonical_json(event.to_dict()) + "\n" for event in mine)
        _write(self.path(mine[0].run_id), lines)

    def append(self, event: Event) -> None:
        raise NotImplementedError("a run is kept as a whole: use keep()")

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        if run_id not in self._read:
            try:
                lines = self.path(run_id).read_bytes().splitlines()
                self._read[run_id] = [Event.from_dict(loads(line)) for line in lines]
            except (FileNotFoundError, ContractError):  # deleted, or changed beyond reading
                self._read[run_id] = []
        mine = [e for e in self._read[run_id] if (e.org_id, e.project_id) == (org_id, project_id)]
        return [event for event in mine if event.seq > after_seq][:1000]

    def path(self, run_id: str) -> Path:
        return self.directory / "events" / f"{hashlib.sha256(run_id.encode()).hexdigest()[:40]}.jsonl"


def _read(path: Path, kind: Any) -> Any:
    try:
        return kind.from_dict(loads(path.read_bytes()))
    except (FileNotFoundError, ContractError):
        return None


def id_of(record: Any) -> str:
    """The first id that is not a scope, or else the digest."""
    if isinstance(record, (schema.PriceTable, schema.Scenario, schema.ToolDef)):
        return record.digest()
    skip = ("org_id", "project_id")
    return next(getattr(record, f.name) for f in fields(record) if f.name.endswith("_id") and f.name not in skip)


def _made_at(record: Any) -> int:
    for name in ("created_at_ms", "started_at_ms", "at_ms", "issued_at_ms"):
        if isinstance(at := getattr(record, name, None), int):
            return at
    if isinstance(record, schema.UnverifiedCertificate):
        return record.read_unverified().issued_at_ms
    return 0


def _write(path: Path, text: str) -> None:
    """Whole or not at all, and only for this user: records hold what the tools sent and received."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = path.with_suffix(".part")
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    part.replace(path)


def write_json(path: Path, value: Any) -> None:
    _write(path, json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
