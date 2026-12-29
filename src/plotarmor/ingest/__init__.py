"""Import traces and structured logs from other systems as PlotArmor events.

The public seam is `read(source, context) -> ImportResult`. The result keeps events in order, each
with its contract `source_ref`, every damaged part as a problem, and a capability report that
separates a gap of the format from a gap of this run.
"""

from __future__ import annotations

from collections.abc import Iterable

from plotarmor.contract import Status
from plotarmor.schema import SourceRef

from .custom import CUSTOM_TARGETS, read_custom, validate_mapping
from .detect import detect
from .logs import read_logs
from .model import build
from .otel import read_otel
from .source import SourceEncodingError, read_source
from .types import (
    ALL_CAPABILITIES,
    Capability,
    CapabilityGap,
    CapabilityReport,
    Format,
    ImportContext,
    ImportResult,
    Place,
    Problem,
    Ref,
    make_capability_report,
)

__all__ = [
    "ALL_CAPABILITIES",
    "CUSTOM_TARGETS",
    "Capability",
    "CapabilityGap",
    "CapabilityReport",
    "Format",
    "ImportContext",
    "ImportResult",
    "Place",
    "Problem",
    "SourceRef",
    "Status",
    "read",
    "validate_mapping",
]


def read(source: bytes | str | Iterable[str | bytes], context: ImportContext) -> ImportResult:
    """Read a trace or log source as PlotArmor events without inventing missing evidence."""
    if not isinstance(context, ImportContext):
        raise ValueError("context must be an ImportContext")
    mapping_paths = validate_mapping(context.mapping) if context.mapping is not None else None
    try:
        source_text = read_source(source, context.source_name)
    except SourceEncodingError as exc:
        reference = Ref(
            context.source_name,
            Place(max(1, exc.line), max(1, exc.column), "$"),
            exc.sha256,
        )
        problem = Problem("invalid_encoding", str(exc), reference)
        report = make_capability_report(None, set(), set())
        return ImportResult(None, "source is not UTF-8 text", (), (problem,), report)

    detection = detect(source_text.text, has_mapping=context.mapping is not None)
    if detection.format is None:
        problem = Problem(
            "unclear_format",
            "format is unclear: " + detection.reason + ". Supply a supported format or a custom mapping.",
            source_text.ref,
        )
        report = make_capability_report(None, set(), set())
        return ImportResult(None, detection.reason, (), (problem,), report)

    if detection.format is Format.OTEL:
        collector = read_otel(source_text, context)
    elif detection.format is Format.LOGS:
        collector = read_logs(source_text, context)
    else:
        assert mapping_paths is not None
        collector = read_custom(source_text, context, mapping_paths)
    return build(collector, context, detection.format, detection.reason)
