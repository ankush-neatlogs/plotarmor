"""Exact references to stored records, and the checks that rest on them."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from plotarmor.contract import ContractError, Status
from plotarmor.schema.base import FreeText, Positive, Record, Sha256, sha256_of


class RecordType(StrEnum):
    """What a reference points into. Everything that happened in a run is an event."""

    EVENT = "event"  # record_id is the seq
    RUN_RESULT = "run_result"  # record_id is the run_id
    ACTION_RECEIPT = "action_receipt"
    CLAIM_RECEIPT = "claim_receipt"
    ECONOMICS = "economics"
    PRICE_TABLE = "price_table"
    TOOL_DEFINITION = "tool_definition"  # record_id is the digest
    SCENARIO = "scenario"  # record_id is the digest
    PASSPORT = "passport"  # record_id is the run_id
    CLAIM_REPORT = "claim_report"
    RECEIPT_REPORT = "receipt_report"
    DRIFT = "drift"


@dataclass(frozen=True, slots=True)
class Quote(Record):
    """`text` is exactly value[start:end], counted in Unicode code points."""

    start: int
    end: Positive
    text: FreeText

    def validate(self) -> None:
        if self.end - self.start != len(self.text) or not self.text:
            raise ContractError("text", "must be as long as end - start, and not empty")


@dataclass(frozen=True, slots=True)
class EvidenceRef(Record):
    """`path` leads from the record to the value, split on dots. `sha256` is the hash of that value,
    so a record that changed later no longer counts as evidence."""

    run_id: str | None
    record_type: RecordType
    record_id: str
    path: str
    sha256: Sha256
    quote: Quote | None = None

    @classmethod
    def to(
        cls,
        run_id: str | None,
        record_type: RecordType,
        record_id: str,
        record: dict[str, Any],
        path: str,
        quote: Quote | None = None,
    ) -> EvidenceRef:
        """Refer to a value in the JSON form of a record. Raises ContractError if it is not there."""
        ref = cls(run_id, record_type, record_id, path, sha256_of(at(record, path)), quote)
        ref.verify(record)
        return ref

    def verify(self, record: dict[str, Any]) -> None:
        """Raise ContractError unless `record` still holds the value and the quote."""
        value = at(record, self.path)
        if sha256_of(value) != self.sha256:
            raise ContractError(self.path, "is not the value that was cited")
        if self.quote is not None:
            found = value[self.quote.start : self.quote.end] if isinstance(value, str) else None
            if found != self.quote.text:
                raise ContractError(self.path, "does not hold the quoted text at that place")


def at(record: Any, path: str) -> Any:
    node = record
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isascii() and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise ContractError(path, "is not in the record")
    return node


@dataclass(frozen=True, slots=True)
class RecordRef(Record):
    """A link to a whole stored record. `sha256` is its digest."""

    record_type: RecordType
    record_id: str
    sha256: Sha256


# --- Where references lead -------------------------------------------------------------------------


class EvidenceSource(Protocol):
    """The stored records of one project, in their JSON form. None: it is not stored."""

    def event(self, run_id: str, seq: int) -> dict[str, Any] | None: ...

    def record(self, kind: RecordType, record_id: str) -> dict[str, Any] | None: ...


# The field that holds the id. A price table, a scenario and a tool definition are named by their digest.
_ID_FIELDS = {
    RecordType.EVENT: "seq",
    RecordType.RUN_RESULT: "run_id",
    RecordType.ACTION_RECEIPT: "receipt_id",
    RecordType.CLAIM_RECEIPT: "receipt_id",
    RecordType.ECONOMICS: "economics_id",
    RecordType.PASSPORT: "run_id",
    RecordType.CLAIM_REPORT: "report_id",
    RecordType.RECEIPT_REPORT: "report_id",
    RecordType.DRIFT: "report_id",
}


def id_of(kind: RecordType, record: Mapping[str, Any]) -> str:
    """The id under which a reference names this record."""
    field = _ID_FIELDS.get(kind)
    return sha256_of(record) if field is None else str(record[field])


def resolve_evidence(
    ref: EvidenceRef | RecordRef, source: EvidenceSource, org_id: str, project_id: str
) -> dict[str, Any] | str:
    """The record that a reference leads to, or what is wrong with the reference.

    Every part of PlotArmor that relies on evidence calls this first. The record must be stored, in
    this project, under this id and run, and still hold what was cited.
    """
    kind, name = ref.record_type, f"{ref.record_type} {ref.record_id}"
    if kind is RecordType.EVENT:
        run_id = ref.run_id if isinstance(ref, EvidenceRef) else None
        if run_id is None or re.fullmatch(r"[1-9][0-9]{0,15}", ref.record_id) is None:
            return f"{name}, which names no event of a run"
        name = f"event {ref.record_id} of {run_id}"
        record = source.event(run_id, int(ref.record_id))
    else:
        record = source.record(kind, ref.record_id)
    if record is None or _scope(kind, record) not in (None, (org_id, project_id)):
        return f"{name}, which is not stored"  # the same words for a record of someone else
    if id_of(kind, record) != ref.record_id:
        return f"{name}, because another record is stored in its place"
    if isinstance(ref, RecordRef):
        return record if sha256_of(record) == ref.sha256 else f"{name}, because it was changed"
    if record.get("run_id") != ref.run_id:
        return f"{name}, because it is about another run"
    try:
        ref.verify(record)
    except ContractError as exc:
        return f"{name}, because {exc}"
    return record


def _scope(kind: RecordType, record: Mapping[str, Any]) -> tuple[str, str] | None:
    """None for a price table, a scenario and a tool definition, which name no tenant."""
    if kind not in _ID_FIELDS:
        return None
    holder = {RecordType.RUN_RESULT: "scope", RecordType.ACTION_RECEIPT: "action"}.get(kind)
    where = record[holder] if holder else record
    return where["org_id"], where["project_id"]


# --- Checks ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Check(Record):
    """One checked rule, such as `toolcert.pagination` for one tool.

    It is the `Finding` of the referee for evidence beyond one run. `measured` and `limit` are shown
    side by side.
    """

    check: str
    subject: str | None
    status: Status
    summary: str
    evidence: tuple[EvidenceRef, ...] = ()
    missing: tuple[str, ...] = ()
    measured: Any = None
    limit: Any = None

    def validate(self) -> None:
        if (self.status is Status.NOT_ASSESSED) != bool(self.missing):
            raise ContractError("missing", "is for not_assessed, and must then say what is missing")
        if self.status not in (Status.NOT_ASSESSED, Status.NOT_APPLICABLE) and not self.evidence:
            raise ContractError("evidence", f"{self.status} needs evidence")


def combine(statuses: Iterable[Status]) -> Status:
    """The status of several checks together: the first of these that occurs. With nothing that
    applies, nothing was assessed."""
    found = set(statuses)
    for status in (Status.NOT_MET, Status.INCONCLUSIVE, Status.NOT_ASSESSED, Status.MET):
        if status in found:
            return status
    return Status.NOT_ASSESSED
