"""Records as files in one directory, for one person on one machine.

    records/KIND/HASH.json    one record, named after the hash of its id
    events/HASH.jsonl         the events of one run
    revocations.json          the ids of all revoked assessments, so that a revocation cannot get lost unseen

It follows `RecordStore`. A record that is not there is None, and one that is there and cannot be read raises
`Unreadable`: whoever took the two for the same would call a revoked certificate valid. Only revocations may
come from several processes at the same time: `assess` fills a directory alone.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import fields
from pathlib import Path
from typing import Any

from plotarmor import schema
from plotarmor.agents.trial import LEGACY_PROJECT, ORGANIZATION, PROJECT
from plotarmor.certificate import StoredEvidence
from plotarmor.contract import RunResult, canonical_json, loads
from plotarmor.interfaces import Conflict, Page, check_scope
from plotarmor.schema import ContractError, Event, Passport, RecordType

KINDS: dict[str, Any] = {
    cls.__name__: cls
    for cls in (
        schema.ActionReceipt, schema.Assessment, schema.ClaimReceipt, schema.ClaimReport, schema.DriftReport,
        schema.OutcomeEconomics, Passport, schema.PriceTable, schema.ReceiptReport, schema.Revocation, RunResult,
        schema.Scenario, schema.ToolDef, schema.UnverifiedCertificate,
    )
}  # fmt: skip


class Unreadable(Exception):
    """Something is stored in this place, and nobody can say what. The message names the file."""


INDEX_SCHEMA = "plotarmor.revocation-index/v1"


class DirectoryRecords:
    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)

    def put(self, org_id: str, project_id: str, record: Any) -> None:
        check_scope(org_id, project_id, record)
        if not (self.directory / "records").exists():  # a new directory. An older one without an index stays so
            self._write_index(set())
        if not isinstance(record, schema.Revocation):
            return self._put(record)
        with self._locked():
            # The index comes first, so that a crash in between leaves no certificate valid.
            self._write_index(self._index() | {record.assessment_id})
            self._put(record)

    def _put(self, record: Any) -> None:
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
        if kind is schema.Revocation:
            if not self.directory.exists():
                return None
            with self._locked():
                return self._revocation(org_id, project_id, id)
        path = self._path(kind, id)
        found = _read(path, kind)
        if found is None or not _belongs(org_id, project_id, found):
            return None
        if id_of(found) != id:
            raise Unreadable(f"{path} holds another record than its name says")
        return found

    def _revocation(self, org_id: str, project_id: str, assessment_id: str) -> schema.Revocation | None:
        """None means "not revoked", so nothing may be in doubt. Everything in the folder must be a readable
        revocation, whatever its name, one that names this assessment counts, and the index must agree."""
        expected, mine, ids = self._path(schema.Revocation, assessment_id), None, set()
        for path in self._entries(schema.Revocation):
            found = _read(path, schema.Revocation)
            if found is None:
                raise Unreadable(f"{path} was removed while it was read")
            ids.add(found.assessment_id)
            if found.assessment_id == assessment_id and _belongs(org_id, project_id, found):
                mine = found
            elif found.assessment_id == assessment_id or path == expected:
                raise Unreadable(f"{path} holds another record than its name says")
        if mine is None and ids != (listed := self._index()):
            lost = ", ".join(sorted(listed - ids)) or "none"
            raise Unreadable(
                f"{self._index_path()} does not agree with {expected.parent}. Revocations that are gone: {lost}. "
                "Bring them back from a backup, or assess the version again"
            )
        return mine

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """The index and the folder change together, also when several processes revoke at the same time."""
        import fcntl  # not on Windows, where everything but revocations still works

        handle = os.open(self.directory, os.O_RDONLY)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)  # the system ends it with the process
            yield
        finally:
            os.close(handle)

    def _index_path(self) -> Path:
        return self.directory / "revocations.json"

    def _index(self) -> set[str]:
        if (raw := _bytes(path := self._index_path())) is None:
            raise Unreadable(
                f"{path} is not there, so a revocation may have got lost. An older PlotArmor did not write it. "
                "Assess the version again"
            )
        try:
            found = loads(raw)
        except ContractError as exc:
            raise Unreadable(f"{path} cannot be read: {exc}") from exc
        ids = found.get("assessment_ids") if isinstance(found, dict) else None
        if (
            not isinstance(ids, list) or not all(isinstance(id, str) for id in ids)
            or found != {"schema_version": INDEX_SCHEMA, "assessment_ids": sorted(set(ids))}
        ):  # fmt: skip
            raise Unreadable(f"{path} is no list of revocations")
        return set(ids)

    def _write_index(self, ids: set[str]) -> None:
        write_json(self._index_path(), {"schema_version": INDEX_SCHEMA, "assessment_ids": sorted(ids)})

    def has_file(self, kind: Any, id: str) -> bool:
        return os.path.lexists(self._path(kind, id))

    def every(self, org_id: str, project_id: str, kind: Any) -> list[Any]:
        """All records of this project, newest first."""
        found = [_read(path, kind) for path in self._entries(kind) if path.suffix == ".json"]
        mine = [record for record in found if record is not None and _belongs(org_id, project_id, record)]
        return sorted(mine, key=_record_order, reverse=True)

    def _entries(self, kind: Any) -> list[Path]:
        folder = self.directory / "records" / kind.__name__
        try:
            # Not glob(): it says nothing about a folder that it cannot read.
            return sorted(folder / name for name in os.listdir(folder) if name != ".DS_Store")  # macOS makes it
        except OSError as exc:
            if isinstance(exc, FileNotFoundError) and not _leads_nowhere(folder):
                return []
            raise Unreadable(f"{folder} cannot be read: {exc.strerror or exc}") from exc

    def list(
        self, org_id: str, project_id: str, kind: Any, *, where: Mapping[str, str] | None = None,
        cursor: str | None = None, limit: int = 50,
    ) -> Page:  # fmt: skip
        mine = self.every(org_id, project_id, kind)
        found = [r for r in mine if all(getattr(r, k) == v for k, v in (where or {}).items())]
        start = int(cursor or 0)
        end = start + min(limit, 200)
        return Page(tuple(found[start:end]), str(end) if end < len(found) else None)

    def _path(self, kind: Any, id: str) -> Path:
        # An id can be any text, so it never becomes a file name itself.
        return self.directory / "records" / kind.__name__ / f"{hashlib.sha256(id.encode()).hexdigest()[:40]}.json"


def scopes(directory: str | os.PathLike[str]) -> set[tuple[str, str]]:
    """Find project scopes in stored record files without trusting their file names."""
    found: set[tuple[str, str]] = set()
    root = Path(directory) / "records"
    if not root.is_dir():
        return found
    for path in root.glob("*/*.json"):
        try:
            data = loads(path.read_bytes())
        except (OSError, ContractError):
            continue
        owner = data.get("assessment", data) if isinstance(data, dict) else None
        if isinstance(owner, dict):
            org_id, project_id = owner.get("org_id"), owner.get("project_id")
            if isinstance(org_id, str) and isinstance(project_id, str):
                found.add((org_id, project_id))
    return found


def scope_for(directory: str | os.PathLike[str]) -> tuple[str, str]:
    """Use the current scope, or the old local/trials scope for records made before CLI-016."""
    found = scopes(directory)
    current = (ORGANIZATION, PROJECT)
    legacy = (ORGANIZATION, LEGACY_PROJECT)
    if current in found or legacy not in found:
        return current
    return legacy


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
            lines = _bytes(path := self.path(run_id)) or b""
            try:
                self._read[run_id] = [Event.from_dict(loads(line)) for line in lines.splitlines()]
            except ContractError as exc:
                raise Unreadable(f"{path} cannot be read: {exc}") from exc
        mine = [e for e in self._read[run_id] if (e.org_id, e.project_id) == (org_id, project_id)]
        return [event for event in mine if event.seq > after_seq][:1000]

    def path(self, run_id: str) -> Path:
        return self.directory / "events" / f"{hashlib.sha256(run_id.encode()).hexdigest()[:40]}.jsonl"


class DirectoryEvidence(StoredEvidence):
    """What a file that cannot be read says is no evidence, just like one that was deleted: the check that
    cites it is then open."""

    def __init__(self, directory: str | os.PathLike[str], org_id: str, project_id: str) -> None:
        super().__init__(DirectoryEvents(directory), DirectoryRecords(directory), org_id, project_id)

    def event(self, run_id: str, seq: int) -> dict[str, Any] | None:
        try:
            return super().event(run_id, seq)
        except Unreadable:
            return None

    def record(self, kind: RecordType, record_id: str) -> dict[str, Any] | None:
        try:
            return super().record(kind, record_id)
        except Unreadable:
            return None


def _read(path: Path, kind: Any) -> Any:
    """None only if there is nothing in this place."""
    if (raw := _bytes(path)) is None:
        return None
    try:
        found = kind.from_dict(loads(raw))
        if isinstance(found, schema.UnverifiedCertificate):
            found.read_unverified()  # its payload is JSON of its own
    except ContractError as exc:
        raise Unreadable(f"{path} cannot be read: {exc}") from exc
    return found


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not (_leads_nowhere(path) or _leads_nowhere(path.parent)):
            return None
        raise Unreadable(f"{path} cannot be read: {exc.strerror or exc}") from exc


def _leads_nowhere(path: Path) -> bool:
    """A link to a place that is not there, such as a disk that is not connected."""
    return path.is_symlink() and not path.exists()


def _belongs(org_id: str, project_id: str, record: Any) -> bool:
    try:
        check_scope(org_id, project_id, record)
    except ContractError:
        return False
    return True


def id_of(record: Any) -> str:
    """The first id that is not a scope, or else the digest."""
    if isinstance(record, (schema.PriceTable, schema.Scenario, schema.ToolDef)):
        return record.digest()
    skip = ("org_id", "project_id")
    return next(getattr(record, f.name) for f in fields(record) if f.name.endswith("_id") and f.name not in skip)


def _record_order(record: Any) -> tuple[int, int, str]:
    if isinstance(record, schema.DriftReport):
        return (record.created_at_ms or 0, record.window.to_ms, id_of(record))
    return (_made_at(record), 0, id_of(record))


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
