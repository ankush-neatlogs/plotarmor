"""Exact references to stored records, and the checks that rest on them."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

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
