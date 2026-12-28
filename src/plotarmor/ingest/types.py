"""Public types for importing traces and logs into PlotArmor events."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Mapping

from plotarmor.contract import Status
from plotarmor.schema import Event, RunContext


class Format(StrEnum):
    OTEL = "otel"
    LOGS = "jsonl"
    CUSTOM = "custom"


class Capability(StrEnum):
    TOOL_CALLS = "tool_calls"
    RESULTS = "results"
    ERRORS = "errors"
    TIMINGS = "timings"
    IDEMPOTENCY_KEYS = "idempotency_keys"
    TOKENS = "tokens"
    FINAL_MESSAGE = "final_message"
    REQUESTS = "requests"
    EFFECTS = "effects"


ALL_CAPABILITIES: tuple[Capability, ...] = tuple(Capability)


@dataclass(frozen=True, slots=True)
class Place:
    """Where a part of the source is. `line` and `column` are 1-based when known."""

    line: int | None = None
    column: int | None = None
    path: str = ""


@dataclass(frozen=True, slots=True)
class SourceRef:
    """A part of the raw source: its name, place and SHA-256 of the original text."""

    source: str
    position: Place
    sha256: str

    def with_path(self, suffix: str) -> SourceRef:
        base = self.position.path
        path = f"{base}.{suffix}" if base else suffix
        return SourceRef(self.source, Place(self.position.line, self.position.column, path), self.sha256)


@dataclass(frozen=True, slots=True)
class Problem:
    """One damaged or unsupported part of the source, kept next to the events it affects."""

    code: str
    message: str
    ref: SourceRef

    @property
    def place(self) -> Place:
        return self.ref.position

    @property
    def source(self) -> str:
        return self.ref.source

    @property
    def sha256(self) -> str:
        return self.ref.sha256


@dataclass(frozen=True, slots=True)
class ImportContext:
    """The run the source belongs to, the source name, and an optional custom mapping."""

    run: RunContext
    source_name: str = "source"
    mapping: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.run, RunContext):
            raise ValueError("run must be a RunContext")
        if not isinstance(self.source_name, str) or not self.source_name.strip():
            raise ValueError("source_name must be a non-empty string")
        if self.mapping is not None and not isinstance(self.mapping, Mapping):
            raise ValueError("mapping must be a mapping of source paths to field names")


@dataclass(frozen=True, slots=True)
class CapabilityGap:
    """A kind of evidence this run does not show, with the cause: format or run."""

    capability: Capability
    status: Status
    cause: Literal["format", "run"]
    reason: str


@dataclass(frozen=True, slots=True)
class CapabilityReport:
    """What the format can show at all, what this source shows, and the missing kinds."""

    supported: frozenset[Capability]
    present: frozenset[Capability]
    gaps: tuple[CapabilityGap, ...]

    def can_show(self, capability: Capability) -> bool:
        return capability in self.supported

    def has(self, capability: Capability) -> bool:
        return capability in self.present


def make_capability_report(
    format_name: Format | None,
    supported: set[Capability] | frozenset[Capability],
    present: set[Capability] | frozenset[Capability],
) -> CapabilityReport:
    sup = frozenset(supported)
    pres = frozenset(present) & sup
    gaps: list[CapabilityGap] = []
    for capability in ALL_CAPABILITIES:
        if capability in pres:
            continue
        if capability not in sup:
            if format_name is None:
                reason = "the format was not detected, so it cannot show " + capability.value
            else:
                reason = f"{format_name.value} cannot show {capability.value}"
            gaps.append(CapabilityGap(capability, Status.NOT_ASSESSED, "format", reason))
        else:
            gaps.append(
                CapabilityGap(
                    capability,
                    Status.NOT_ASSESSED,
                    "run",
                    f"this source has no {capability.value} evidence",
                )
            )
    return CapabilityReport(sup, pres, tuple(gaps))


@dataclass(frozen=True, slots=True)
class ImportResult:
    """The events in order, one source reference per event, problems, and capabilities."""

    format: Format | None
    reason: str
    events: tuple[Event, ...]
    refs: tuple[SourceRef, ...]
    problems: tuple[Problem, ...]
    capabilities: CapabilityReport

    def __post_init__(self) -> None:
        if len(self.events) != len(self.refs):
            raise ValueError("refs must have one entry for each event")

    @property
    def event_refs(self) -> tuple[SourceRef, ...]:
        return self.refs
