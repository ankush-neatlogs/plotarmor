"""Choose a source format, state why, and refuse when the source is unclear."""

from __future__ import annotations

from dataclasses import dataclass

from plotarmor.contract import ContractError, loads

from .types import Format

OTLP_KEYS = ("resourceSpans", "resource_spans")
LOG_KEYS = (
    "kind",
    "type",
    "event",
    "event_type",
    "message",
    "msg",
    "content",
    "body",
    "tool",
    "tool_name",
    "timestamp",
    "time",
    "ts",
    "level",
    "severity",
)


@dataclass(frozen=True, slots=True)
class Detection:
    format: Format | None
    reason: str


def _logs_look(line: str) -> bool:
    try:
        value = loads(line)
    except ContractError:
        return False
    return isinstance(value, dict)


def detect(text: str, has_mapping: bool) -> Detection:
    if has_mapping:
        return Detection(Format.CUSTOM, "a custom mapping is supplied")
    if not text.strip():
        return Detection(None, "source is empty")
    try:
        document = loads(text)
    except ContractError:
        document = None
        parsed_whole = False
    else:
        parsed_whole = True

    if parsed_whole:
        if isinstance(document, dict):
            for key in OTLP_KEYS:
                if key in document:
                    return Detection(Format.OTEL, f"root object has OTLP key {key!r}")
            found = [key for key in LOG_KEYS if key in document]
            if found:
                return Detection(
                    Format.LOGS,
                    "single JSON object has structured log fields: " + ", ".join(found[:3]),
                )
            return Detection(
                None,
                "JSON object is not OTLP and has no structured log fields; a custom mapping is needed",
            )
        if isinstance(document, list):
            return Detection(None, "JSON array has no custom mapping")
        return Detection(None, "JSON value is not an object with OTLP or log fields")

    nonempty = [line for line in text.splitlines() if line.strip()]
    if not nonempty:
        return Detection(None, "source is empty")
    objects = sum(1 for line in nonempty if _logs_look(line))
    bad = len(nonempty) - objects
    if objects == 0:
        return Detection(None, "source is not valid JSON and no line is a JSON object")
    if objects >= bad:
        if bad == 0:
            return Detection(Format.LOGS, f"each of {objects} lines is a JSON object")
        return Detection(
            Format.LOGS,
            f"{objects} of {len(nonempty)} lines are JSON objects; damaged lines become problems",
        )
    return Detection(
        None,
        f"source is not JSON Lines: only {objects} of {len(nonempty)} lines are JSON objects",
    )
