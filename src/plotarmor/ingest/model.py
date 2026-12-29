"""Shared normalization: raw records become ordered PlotArmor events with stable ids."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, TypeVar

from plotarmor.contract import MAX_DEPTH, MAX_INT, MAX_RECORDS, ContractError, Effect, Request, canonical_json, loads
from plotarmor.runtime.payloads import payload as without_secrets
from plotarmor.runtime.payloads import safe_error
from plotarmor.schema import (
    Body,
    Delegation,
    EffectsRead,
    Event,
    Message,
    ModelUsage,
    Payload,
    PayloadState,
    ResultStatus,
    Role,
    RunStarted,
    SideEffectKind,
    ToolCall,
    ToolDef,
    ToolResult,
)
from plotarmor.schema.base import copy_json

from .source import sha256_text
from .types import (
    Capability,
    ImportContext,
    ImportResult,
    Problem,
    Ref,
    event_source_ref,
    make_capability_report,
)

_CLIP_MARKERS = (
    "[truncated]",
    "[clipped]",
    "<truncated>",
    "<clipped>",
    "(truncated)",
    "(clipped)",
    "…(truncated)",
    "…(clipped)",
    "… [truncated]",
    "… [clipped]",
    "... [truncated]",
    "... [clipped]",
    "__truncated__",
    "__clipped__",
)


@dataclass(slots=True)
class RawCall:
    key: str
    call_id: str | None
    tool: Any
    tool_version: Any = None
    arguments: Any = None
    arguments_present: bool = True
    arguments_clipped: bool = False
    idempotency_key: Any = None
    model_call_id: Any = None
    retry_of: Any = None
    at_ms: int | None = None
    ref: Ref | None = None


@dataclass(slots=True)
class RawResult:
    call_key: str | None
    call_id: Any
    status: ResultStatus
    result: Any = None
    result_present: bool = False
    result_clipped: bool = False
    error_code: Any = None
    error_message: Any = None
    duration_ms: int | None = None
    at_ms: int | None = None
    ref: Ref | None = None


@dataclass(slots=True)
class RawMessage:
    message_id: str | None
    role: Any
    content: Any
    content_present: bool
    content_clipped: bool = False
    final: bool = False
    at_ms: int | None = None
    ref: Ref | None = None


@dataclass(slots=True)
class RawUsage:
    usage_id: str | None
    model: Any
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cost_microusd: int | None = None
    chose: tuple[str, ...] = ()
    child_call_keys: tuple[str, ...] = ()
    at_ms: int | None = None
    ref: Ref | None = None


@dataclass(slots=True)
class RawDelegation:
    child_run_id: str | None
    child_agent: Any
    call_id: str | None = None
    parent_call_key: str | None = None
    at_ms: int | None = None
    ref: Ref | None = None


@dataclass(slots=True)
class RawEffects:
    tools: tuple[str, ...]
    effects: tuple[Effect, ...]
    at_ms: int | None = None
    ref: Ref | None = None


@dataclass(slots=True)
class RawRequests:
    requests: tuple[Request, ...]
    ref: Ref | None = None


def record_trace_ids(record: dict[str, Any]) -> set[str]:
    return {
        value for key in ("trace_id", "traceId")
        if isinstance(value := record.get(key), str) and value.strip()
    }


_Record = TypeVar("_Record")


@dataclass(slots=True)
class Collector:
    source_name: str
    whole_ref: Ref
    calls: list[RawCall] = field(default_factory=list)
    results: list[RawResult] = field(default_factory=list)
    messages: list[RawMessage] = field(default_factory=list)
    usages: list[RawUsage] = field(default_factory=list)
    delegations: list[RawDelegation] = field(default_factory=list)
    effects: list[RawEffects] = field(default_factory=list)
    requests: list[RawRequests] = field(default_factory=list)
    requests_seen: bool = False
    problems: list[Problem] = field(default_factory=list)
    supported: set[Capability] = field(default_factory=set)
    present: set[Capability] = field(default_factory=set)
    simulated_keys: set[str] = field(default_factory=set)

    def problem(self, code: str, message: str, ref: Ref | None) -> None:
        self.problems.append(Problem(code, message, ref or self.whole_ref))

    def select_trace(
        self,
        records: list[tuple[str | None, Ref, _Record]],
        requested: str | None,
        *,
        require_id: bool = False,
    ) -> list[tuple[Ref, _Record]]:
        ids = sorted({trace for trace, _, _ in records if trace is not None})
        if ids or require_id or requested is not None:
            for trace, ref, _ in records:
                if trace is None:
                    self.problem("missing_trace_id", "record has no trace id; it is not assigned to a trace", ref)
        if requested is not None and requested not in ids:
            self.problem(
                "trace_not_found",
                f"trace id {requested!r} is not in the source; trace ids: {', '.join(ids) or 'none'}",
                self.whole_ref,
            )
            return []
        if requested is None and len(ids) > 1:
            self.problem(
                "multiple_traces",
                f"source has more than one trace id: {', '.join(ids)}; set context.trace_id to choose one",
                self.whole_ref,
            )
            return []
        if require_id and not ids:
            return []
        selected = requested or (ids[0] if ids else None)
        return [(ref, record) for trace, ref, record in records if trace == selected]

    def simulated(self, key: str | None, ref: Ref | None) -> None:
        if key is not None and key in self.simulated_keys:
            return
        if key is not None:
            self.simulated_keys.add(key)
        self.problem(
            "simulated_tool_call",
            "tool call is marked simulated or replayed; not imported as a real call",
            ref,
        )


def _fallback_signature(value: Any) -> str:
    """A bounded, deterministic signature for a value that is too deep for JSON text."""
    digest = hashlib.sha256()
    stack: list[tuple[str, Any, int]] = [("", value, 0)]
    visited = 0
    while stack and visited < 20_000:
        label, item, depth = stack.pop()
        visited += 1
        digest.update(label.encode("utf-8", "replace"))
        if depth > MAX_DEPTH:
            digest.update(b"<max_depth>")
            continue
        if isinstance(item, dict):
            digest.update(b"{")
            keys = list(item.keys())[:MAX_RECORDS]
            for key in reversed(sorted(keys, key=str)):
                stack.append((str(key), item[key], depth + 1))
        elif isinstance(item, (list, tuple)):
            digest.update(b"[")
            for index in range(min(len(item), MAX_RECORDS) - 1, -1, -1):
                stack.append((str(index), item[index], depth + 1))
        elif isinstance(item, str):
            digest.update(b"s")
            digest.update(item.encode("utf-8", "replace"))
        elif isinstance(item, bool):
            digest.update(b"t" if item else b"f")
        elif isinstance(item, (int, float)):
            digest.update(b"n")
            digest.update(str(item).encode("ascii", "replace"))
        elif item is None:
            digest.update(b"z")
        else:
            digest.update(b"?")
            digest.update(type(item).__name__.encode("ascii", "replace"))
    return "sha256:" + digest.hexdigest()


def content_signature(value: Any) -> str:
    try:
        return canonical_json(value)
    except (TypeError, ValueError, RecursionError):
        return _fallback_signature(value)


def contains_clipped_marker(value: Any, max_depth: int = MAX_DEPTH) -> bool:
    stack: list[tuple[Any, int]] = [(value, 0)]
    visited = 0
    while stack and visited < 20_000:
        item, depth = stack.pop()
        visited += 1
        if depth > max_depth:
            continue
        if isinstance(item, str):
            lower = item.lower()
            if any(marker in lower for marker in _CLIP_MARKERS):
                return True
        elif isinstance(item, dict):
            for key, child in list(item.items())[:200]:
                if isinstance(key, str):
                    lower_key = key.lower()
                    if any(marker in lower_key for marker in _CLIP_MARKERS):
                        return True
                stack.append((child, depth + 1))
        elif isinstance(item, (list, tuple)):
            for child in list(item)[:200]:
                stack.append((child, depth + 1))
    return False


def exceeds_depth(value: Any, max_depth: int = MAX_DEPTH) -> bool:
    stack: list[tuple[Any, int]] = [(value, 0)]
    visited = 0
    while stack and visited < 20_000:
        item, depth = stack.pop()
        visited += 1
        if depth > max_depth:
            return True
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in list(item.values())[:MAX_RECORDS])
        elif isinstance(item, (list, tuple)):
            stack.extend((child, depth + 1) for child in list(item)[:MAX_RECORDS])
    return False


_REDACTED_MARKER = re.compile(r"\[redacted[^\]]*\]|<redacted>", re.IGNORECASE)


def redaction_paths(value: Any, max_depth: int = MAX_DEPTH) -> tuple[str, ...]:
    found: list[str] = []
    stack: list[tuple[Any, str, int]] = [(value, "", 0)]
    visited = 0
    while stack and visited < 20_000:
        item, path, depth = stack.pop()
        visited += 1
        if depth > max_depth:
            continue
        if isinstance(item, str):
            if _REDACTED_MARKER.search(item):
                found.append(path)
        elif isinstance(item, dict):
            for key, child in list(item.items())[:MAX_RECORDS]:
                child_path = f"{path}.{key}" if path else str(key)
                stack.append((child, child_path, depth + 1))
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(list(item)[:MAX_RECORDS]):
                child_path = f"{path}.{index}" if path else str(index)
                stack.append((child, child_path, depth + 1))
    return tuple(dict.fromkeys(found))


def normalize_tool_name(raw: Any) -> tuple[str | None, bool]:
    if not isinstance(raw, str) or not raw.strip():
        return None, False
    stripped = raw.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", stripped):
        return stripped, stripped != raw
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", stripped)[:128]
    if not safe:
        return None, False
    return safe, True


def parse_int(value: Any, minimum: int = 0) -> tuple[int | None, str | None]:
    if isinstance(value, bool):
        return None, "must be a whole number"
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        try:
            number = int(value.strip())
        except ValueError:
            return None, "must be a whole number"
    else:
        return None, "must be a whole number"
    if number < minimum or number > MAX_INT:
        return None, f"must be from {minimum} to {MAX_INT}"
    return number, None


_SIMULATED_KEYS = {
    "simulated",
    "is_simulated",
    "was_simulated",
    "replayed",
    "is_replayed",
    "was_replayed",
    "replay",
}


def _truthy_flag(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "simulated", "replayed", "replay"}
    return False


def is_simulated_record(mapping: Any) -> bool:
    """Whether a source record says that its tool call was simulated or replayed."""
    if not isinstance(mapping, dict):
        return False
    for key, value in mapping.items():
        lower = str(key).lower()
        if lower in _SIMULATED_KEYS or lower.endswith(
            (".simulated", ".replayed", ".replay", ".simulation")
        ):
            if _truthy_flag(value):
                return True
        if lower in {"mode", "execution", "call_mode", "status", "outcome", "type"} or lower.endswith(
            (".mode", ".execution", ".call_mode", ".status", ".outcome", ".type")
        ):
            if isinstance(value, str) and value.strip().lower() in {
                "simulated",
                "replayed",
                "replay",
                "simulation",
            }:
                return True
        if lower in {"executed", "ran"} or lower.endswith((".executed", ".ran")):
            if value is False:
                return True
    return False


def parse_metric(value: Any) -> tuple[int | None, str | None]:
    """Parse a token count or cost. A zero from an interface means unknown, never zero."""
    number, error = parse_int(value, minimum=0)
    if error is not None or number is None:
        return None, error
    if number == 0:
        return None, None
    return number, None


def parse_timestamp_ms(value: Any) -> tuple[int | None, str | None]:
    if isinstance(value, bool):
        return None, "timestamp must be milliseconds or ISO-8601 text"
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None, "timestamp must be a finite number"
        number = math.floor(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None, "timestamp is blank"
        if re.fullmatch(r"[+-]?\d+", text):
            try:
                number = int(text)
            except ValueError:
                return None, "timestamp must be milliseconds or ISO-8601 text"
        else:
            iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            try:
                moment = datetime.fromisoformat(iso)
            except ValueError:
                return None, "timestamp must be milliseconds or ISO-8601 text"
            if moment.tzinfo is None:
                return None, "timestamp needs a time zone"
            try:
                number = math.floor(moment.timestamp() * 1000)
            except (OverflowError, OSError, ValueError):
                return None, "timestamp is out of range"
    else:
        return None, "timestamp must be milliseconds or ISO-8601 text"
    if number < 0 or number > MAX_INT:
        return None, f"timestamp must be from 0 to {MAX_INT} milliseconds"
    return number, None


def parse_otlp_ns(value: Any) -> tuple[int | None, str | None]:
    if isinstance(value, bool):
        return None, "time must be nanoseconds since 1970"
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
        number = int(value.strip())
    else:
        return None, "time must be nanoseconds since 1970"
    if number < 0:
        return None, "time must not be negative"
    return number, None


def ns_to_ms(nanoseconds: int) -> int | None:
    milliseconds = nanoseconds // 1_000_000
    if milliseconds < 0 or milliseconds > MAX_INT:
        return None
    return milliseconds


def parse_request(value: Any) -> Request:
    if not isinstance(value, dict):
        raise ValueError("request must be an object")
    for key in ("id", "source", "tool", "fields", "count"):
        if key not in value:
            raise ValueError(f"request is missing {key}")
    request_id, source, tool = value["id"], value["source"], value["tool"]
    if not all(isinstance(item, str) and item.strip() for item in (request_id, source, tool)):
        raise ValueError("request id, source and tool must be non-empty strings")
    fields = value["fields"]
    if not isinstance(fields, dict):
        raise ValueError("request fields must be an object")
    try:
        fields = copy_json(fields)
    except ContractError as exc:
        raise ValueError(f"request fields are not JSON: {exc.message}") from None
    count, error = parse_int(value["count"], minimum=1)
    if error or count is None:
        raise ValueError(f"request count {error or 'is invalid'}")
    return Request(request_id, source, tool, fields, count)


def parse_effect(value: Any) -> Effect:
    if not isinstance(value, dict):
        raise ValueError("effect must be an object")
    for key in ("id", "tool", "fields"):
        if key not in value:
            raise ValueError(f"effect is missing {key}")
    effect_id, tool = value["id"], value["tool"]
    if not all(isinstance(item, str) and item.strip() for item in (effect_id, tool)):
        raise ValueError("effect id and tool must be non-empty strings")
    call_id = value.get("call_id")
    if call_id is not None and (not isinstance(call_id, str) or not call_id.strip()):
        raise ValueError("effect call_id must be a non-empty string or null")
    idempotency_key = value.get("idempotency_key")
    if idempotency_key is not None and (
        not isinstance(idempotency_key, str) or not idempotency_key.strip()
    ):
        raise ValueError("effect idempotency_key must be a non-empty string or null")
    fields = value["fields"]
    if not isinstance(fields, dict):
        raise ValueError("effect fields must be an object")
    try:
        fields = copy_json(fields)
    except ContractError as exc:
        raise ValueError(f"effect fields are not JSON: {exc.message}") from None
    return Effect(effect_id, tool, call_id, idempotency_key, fields)


def maybe_embedded_json(value: Any, field_name: str, ref: Ref, col: Collector) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return loads(value)
            except ContractError as exc:
                col.problem(
                    "invalid_embedded_json",
                    f"embedded JSON in {field_name} is not valid JSON: {exc.message.removeprefix('not valid JSON: ')}",
                    ref.with_path(field_name),
                )
    return value


def payload(value: Any, clipped: bool = False, redacted: tuple[str, ...] = ()) -> Payload:
    """What the recorder would store of it: an import is no way around the redaction."""
    stored = without_secrets(value, clipped=clipped)
    if not redacted or stored.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON):
        return stored
    if stored.state is PayloadState.CLIPPED:
        return stored
    removed = tuple(dict.fromkeys((*redacted, *stored.removed)))
    state = PayloadState.REDACTED if stored.state is PayloadState.COMPLETE else stored.state
    return Payload(state, stored.value, removed, stored.sha256)


def checked_payload(
    col: Collector,
    value: Any,
    clipped: bool,
    field: str,
    ref: Ref,
) -> Payload:
    if exceeds_depth(value):
        col.problem(
            "too_deep",
            f"{field} is nested more than 100 levels deep; stored as not_json",
            ref.with_path(field),
        )
    redacted = redaction_paths(value)
    if redacted:
        col.problem(
            "redacted_value",
            f"{field} contains a redacted placeholder; stored as redacted",
            ref.with_path(field),
        )
    return payload(value, clipped, redacted)


def _record_order(raw: RawCall | RawResult) -> tuple[bool, int, str]:
    assert raw.ref is not None
    return raw.at_ms is None, raw.at_ms or 0, raw.ref.sha256


def _call_signature(raw: RawCall) -> str:
    return content_signature(
        {
            "tool": raw.tool,
            "tool_version": raw.tool_version,
            "arguments": raw.arguments if raw.arguments_present else "<missing>",
            "arguments_present": raw.arguments_present,
            "arguments_clipped": raw.arguments_clipped,
            "idempotency_key": raw.idempotency_key,
            "model_call_id": raw.model_call_id,
            "retry_of": raw.retry_of,
        }
    )


def _result_signature(raw: RawResult) -> str:
    return content_signature(
        {
            "status": raw.status.value,
            "result": raw.result if raw.result_present else "<missing>",
            "result_present": raw.result_present,
            "result_clipped": raw.result_clipped,
            "error_code": raw.error_code,
            "error_message": raw.error_message,
            "duration_ms": raw.duration_ms,
        }
    )


@dataclass(slots=True)
class _AcceptedCall:
    key: str
    raw: RawCall
    resolved_id: str
    body: ToolCall


def _time_of(at_ms: int | None, ref: Ref, col: Collector) -> int | None:
    if at_ms is None:
        already_invalid = any(
            problem.code == "invalid_timestamp"
            and problem.ref.source == ref.source
            and problem.ref.sha256 == ref.sha256
            for problem in col.problems
        )
        if not already_invalid:
            col.problem("missing_timestamp", "timestamp is missing; at_ms is null", ref)
        return None
    if isinstance(at_ms, bool) or not isinstance(at_ms, int) or at_ms < 0 or at_ms > MAX_INT:
        col.problem("invalid_timestamp", "timestamp is out of range; at_ms is null", ref)
        return None
    return at_ms


@dataclass(slots=True)
class _Draft:
    at_ms: int | None
    order_ms: int | None
    priority: int
    stable: str
    ref: Ref
    body: Body

    def sort_key(self) -> tuple[int, int, int, str, str]:
        return (
            0 if self.order_ms is None else 1,
            self.order_ms if self.order_ms is not None else 0,
            self.priority,
            self.stable,
            self.body.digest(),
        )


def _list_position(path: str) -> tuple[str, int] | None:
    bracket = path.rfind("[")
    if bracket < 0 or not path.endswith("]"):
        return None
    try:
        index = int(path[bracket + 1 : -1])
    except ValueError:
        return None
    return path[:bracket], index


def _source_relation(first: _Draft, second: _Draft) -> bool | None:
    first_position, second_position = first.ref.position, second.ref.position
    if first.ref.source != second.ref.source:
        return None
    if first_position.line is not None and second_position.line is not None:
        if first_position.line != second_position.line:
            return first_position.line < second_position.line
    elif first_position.line != second_position.line:
        return None
    first_list, second_list = _list_position(first_position.path), _list_position(second_position.path)
    if first_list is None or second_list is None or first_list[0] != second_list[0]:
        return None
    if first_list[1] == second_list[1]:
        return None
    return first_list[1] < second_list[1]


def _source_sort_key(draft: _Draft) -> tuple[str, int, str, int, int, int, str]:
    position = draft.ref.position
    list_position = _list_position(position.path)
    return (
        draft.ref.source,
        position.line if position.line is not None else MAX_INT,
        list_position[0] if list_position is not None else position.path,
        list_position[1] if list_position is not None else MAX_INT,
        position.column if position.column is not None else MAX_INT,
        draft.priority,
        draft.stable,
    )


def _source_order_is_known(group: list[_Draft]) -> bool:
    calls = [item for item in group if isinstance(item.body, ToolCall)]
    readings = [item for item in group if isinstance(item.body, EffectsRead)]
    return bool(calls) and all(_source_relation(call, reading) is not None for call in calls for reading in readings)


def _ordered_drafts(drafts: list[_Draft], col: Collector) -> list[_Draft]:
    drafts.sort(key=_Draft.sort_key)
    grouped: list[_Draft] = []
    index = 0
    while index < len(drafts):
        first = drafts[index]
        key = first.sort_key()[:2]
        end = index + 1
        while end < len(drafts) and drafts[end].sort_key()[:2] == key:
            end += 1
        group = drafts[index:end]
        if any(isinstance(item.body, EffectsRead) for item in group):
            if _source_order_is_known(group):
                group.sort(key=_source_sort_key)
            else:
                group.sort(key=lambda item: (not isinstance(item.body, EffectsRead), item.sort_key()))
        grouped.extend(group)
        index = end
    drafts[:] = grouped
    calls = {item.body.call_id: item for item in drafts if isinstance(item.body, ToolCall)}
    ordered: list[_Draft] = []
    emitted: set[str] = set()
    for item in drafts:
        if not isinstance(item.body, ToolCall):
            ordered.append(item)
            continue
        # The referee can only retain a retry link to an earlier call.
        chain: dict[str, _Draft] = {}
        current = item
        while isinstance(current.body, ToolCall) and current.body.call_id not in emitted:
            if current.body.call_id in chain:
                col.problem("conflicting_retry", "retry links form a cycle at the same timestamp", current.ref)
                break
            chain[current.body.call_id] = current
            parent = calls.get(current.body.retry_of or "")
            if parent is None or parent.order_ms != current.order_ms:
                break
            current = parent
        ordered.extend(reversed(chain.values()))
        emitted.update(chain)
    return ordered


def _values_equal(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.strip() == right.strip()
    if isinstance(left, str):
        return left.strip() == content_signature(right)
    if isinstance(right, str):
        return content_signature(left) == right.strip()
    return content_signature(left) == content_signature(right)


def _matches_tool_result(value: Any, drafts: list[_Draft]) -> bool:
    for draft in drafts:
        if isinstance(draft.body, ToolResult) and draft.body.result is not None:
            result = draft.body.result
            if result.state in (PayloadState.TOO_LARGE, PayloadState.NOT_JSON):
                continue
            if result.value is not None and _values_equal(value, result.value):
                return True
    return False


def _resolve_calls(col: Collector) -> tuple[list[_AcceptedCall], dict[str, _AcceptedCall]]:
    by_key: dict[str, list[RawCall]] = {}
    for raw in col.calls:
        by_key.setdefault(raw.key, []).append(raw)

    unique_calls: list[RawCall] = []
    for key in sorted(by_key):
        groups: dict[str, list[RawCall]] = {}
        for raw in by_key[key]:
            if not isinstance(raw.ref, Ref):
                raise ValueError("ingest adapter produced a call without a source reference")
            groups.setdefault(_call_signature(raw), []).append(raw)
        for signature in sorted(groups):
            group = sorted(groups[signature], key=_record_order)
            unique_calls.append(group[0])
            for extra in group[1:]:
                col.problem(
                    "duplicate_call",
                    "duplicate tool call record with the same content; one call kept",
                    extra.ref,
                )

    reserved_ids = {raw.call_id for raw in unique_calls if raw.call_id is not None}
    prepared: list[tuple[RawCall, str, str | None]] = []
    for raw in unique_calls:
        assert raw.ref is not None
        signature = _call_signature(raw)
        tool, changed = normalize_tool_name(raw.tool)
        if tool is None:
            col.problem("missing_tool_name", "tool call has no valid tool name; call not imported", raw.ref)
            continue
        if changed:
            col.problem(
                "tool_name_normalized",
                f"tool name {raw.tool!r} is not valid; stored as {tool!r}",
                raw.ref.with_path("tool"),
            )
        if not raw.arguments_present:
            col.problem("missing_arguments", "tool call has no arguments; call not imported", raw.ref)
            continue
        base_id = raw.call_id
        if not isinstance(base_id, str) or not base_id.strip():
            base_id = "call-" + sha256_text(raw.key)[:16]
            while base_id in reserved_ids:
                base_id += "-"
            reserved_ids.add(base_id)
            col.problem(
                "missing_tool_call_id",
                f"tool call has no id; assigned deterministic id {base_id}",
                raw.ref,
            )
        prepared.append((raw, signature, base_id))

    by_base: dict[str, list[tuple[RawCall, str, str]]] = {}
    for raw, signature, base_id in prepared:
        assert base_id is not None
        by_base.setdefault(base_id, []).append((raw, signature, base_id))

    accepted: list[_AcceptedCall] = []
    chosen_by_key: dict[str, _AcceptedCall] = {}
    for base_id in sorted(by_base):
        by_signature: dict[str, list[tuple[RawCall, str, str]]] = {}
        for call_entry in by_base[base_id]:
            by_signature.setdefault(call_entry[1], []).append(call_entry)
        unique_entries: list[tuple[RawCall, str, str]] = []
        for signature in sorted(by_signature):
            same = sorted(by_signature[signature], key=lambda item: _record_order(item[0]))
            unique_entries.append(same[0])
            for extra_entry in same[1:]:
                col.problem(
                    "duplicate_call",
                    "duplicate tool call record with the same content; one kept",
                    extra_entry[0].ref,
                )
        if len(unique_entries) > 1:
            unique_entries.sort(key=lambda item: (not item[0].arguments_clipped, item[1]))
            kept_entry = unique_entries[0]
            for extra_entry in unique_entries[1:]:
                col.problem(
                    "conflicting_call",
                    f"tool call id {base_id!r} has conflicting content; one kept",
                    extra_entry[0].ref,
                )
        else:
            kept_entry = unique_entries[0]
        raw_call, signature, base = kept_entry
        assert raw_call.ref is not None
        resolved_id = base
        tool, _ = normalize_tool_name(raw_call.tool)
        assert tool is not None
        idempotency = (
            raw_call.idempotency_key
            if isinstance(raw_call.idempotency_key, str) and raw_call.idempotency_key.strip()
            else None
        )
        model_call_id = (
            raw_call.model_call_id
            if isinstance(raw_call.model_call_id, str) and raw_call.model_call_id.strip()
            else None
        )
        retry_of = (
            raw_call.retry_of
            if isinstance(raw_call.retry_of, str) and raw_call.retry_of.strip()
            else None
        )
        tool_version = (
            raw_call.tool_version
            if isinstance(raw_call.tool_version, str) and raw_call.tool_version.strip()
            else "unknown"
        )
        try:
            body = ToolCall(
                resolved_id,
                tool,  # type: ignore[arg-type]
                tool_version,
                checked_payload(
                    col,
                    raw_call.arguments,
                    raw_call.arguments_clipped,
                    "arguments",
                    raw_call.ref,
                ),
                idempotency_key=idempotency,
                model_call_id=model_call_id,
                retry_of=retry_of,
            )
        except ContractError as exc:
            col.problem(
                "invalid_tool_call",
                f"tool call cannot be built: {exc.message}",
                raw_call.ref,
            )
            continue
        entry = _AcceptedCall(raw_call.key, raw_call, resolved_id, body)
        accepted.append(entry)
        for equivalent, _, _ in by_signature[signature]:
            chosen_by_key[equivalent.key] = entry
    return accepted, chosen_by_key


def _build_drafts(
    col: Collector,
    context: ImportContext,
) -> tuple[list[_Draft], tuple[Request, ...] | None, bool, set[Capability]]:
    accepted, chosen_by_key = _resolve_calls(col)
    accepted_by_key = chosen_by_key
    executed_ids = {
        entry.body.model_call_id
        for entry in accepted
        if entry.body.model_call_id is not None
    } | {entry.body.call_id for entry in accepted}

    drafts: list[_Draft] = []
    call_times: dict[str, int | None] = {}
    present: set[Capability] = set(col.present)

    for entry in accepted:
        assert entry.raw.ref is not None
        present.add(Capability.TOOL_CALLS)
        if entry.body.idempotency_key is not None:
            present.add(Capability.IDEMPOTENCY_KEYS)
        at_ms = _time_of(entry.raw.at_ms, entry.raw.ref, col)
        call_times[entry.resolved_id] = at_ms
        drafts.append(_Draft(at_ms, at_ms, 30, entry.resolved_id, entry.raw.ref, entry.body))

    results_by_key: dict[str, list[RawResult]] = {}
    unmatched: list[RawResult] = []
    for raw in col.results:
        if raw.ref is None:
            raise ValueError("ingest adapter produced a result without a source reference")
        if raw.call_key is None or raw.call_key not in accepted_by_key:
            unmatched.append(raw)
            continue
        results_by_key.setdefault(accepted_by_key[raw.call_key].key, []).append(raw)

    outcomes: dict[str, RawResult] = {}
    for call_key in sorted(results_by_key):
        call_entry = accepted_by_key[call_key]
        assert call_entry.raw.ref is not None
        candidates: list[RawResult] = []
        for raw in results_by_key[call_key]:
            assert raw.ref is not None
            if raw.status is ResultStatus.OK and not raw.result_present:
                col.problem(
                    "missing_result",
                    "tool result is ok but has no result value; result not imported",
                    raw.ref,
                )
                continue
            candidates.append(raw)
        groups: dict[str, list[RawResult]] = {}
        for raw in candidates:
            groups.setdefault(_result_signature(raw), []).append(raw)
        kept: list[RawResult] = []
        for signature in sorted(groups):
            group = sorted(groups[signature], key=_record_order)
            kept.append(group[0])
            for extra in group[1:]:
                col.problem(
                    "duplicate_result",
                    "duplicate tool result with the same content; one kept",
                    extra.ref,
                )
        kept.sort(
            key=lambda item: (
                not item.result_clipped,
                item.at_ms is None,
                item.at_ms or 0,
                _result_signature(item),
            )
        )
        for extra in kept[1:]:
            col.problem(
                "conflicting_results",
                "tool call has more than one result; one deterministic result kept",
                extra.ref,
            )
        if not kept:
            continue
        raw = kept[0]
        assert raw.ref is not None
        call_time = call_times[call_entry.resolved_id]
        result_time = _time_of(raw.at_ms, raw.ref, col)
        if result_time is not None and call_time is not None and result_time < call_time:
            already_flagged = any(
                problem.code == "clock_backwards"
                and problem.ref.source == raw.ref.source
                and problem.ref.sha256 == raw.ref.sha256
                for problem in col.problems
            )
            if not already_flagged:
                col.problem(
                    "clock_backwards",
                    "tool result time is before its call time; ordered after the call",
                    raw.ref,
                )
        order_ms = result_time
        if result_time is None:
            order_ms = call_time
        elif call_time is not None:
            order_ms = max(result_time, call_time)
        duration = raw.duration_ms
        duration_known = duration is not None
        if duration is not None and (
            isinstance(duration, bool)
            or not isinstance(duration, int)
            or duration < 0
            or duration > MAX_INT
        ):
            col.problem("invalid_duration", "duration is out of range; duration_ms is null", raw.ref)
            duration = None
            duration_known = False
        if not duration_known:
            col.problem("missing_duration", "duration is missing; duration_ms is null", raw.ref)
        try:
            if raw.status is ResultStatus.OK:
                body: Body = ToolResult(
                    call_entry.resolved_id,
                    raw.status,
                    duration,
                    result=checked_payload(col, raw.result, raw.result_clipped, "result", raw.ref),
                )
            else:
                error_code = raw.error_code if isinstance(raw.error_code, str) else ""
                error_message = raw.error_message if isinstance(raw.error_message, str) else ""
                body = ToolResult(
                    call_entry.resolved_id,
                    raw.status,
                    duration,
                    error=safe_error(error_code, error_message, call_entry.raw.arguments),
                )
        except ContractError as exc:
            col.problem(
                "invalid_tool_result",
                f"tool result cannot be built: {exc.message}",
                raw.ref,
            )
            continue
        present.add(Capability.RESULTS)
        if duration_known:
            present.add(Capability.TIMINGS)
        if raw.status is not ResultStatus.OK:
            present.add(Capability.ERRORS)
        outcomes[call_entry.resolved_id] = raw
        drafts.append(_Draft(result_time, order_ms, 50, call_entry.resolved_id, raw.ref, body))

    # A conflicting span may disagree with the chosen outcome, but cannot supply it.
    for raw in unmatched:
        outcome = outcomes.get(raw.call_id)
        if outcome is not None and outcome.call_id == raw.call_id:
            if _result_signature(raw) != _result_signature(outcome):
                col.problem("conflicting_results", "result belongs to a conflicting call; not imported", raw.ref)
            else:
                col.problem("duplicate_result", "duplicate tool result with the same content; one kept", raw.ref)
        else:
            col.problem(
                "result_without_call",
                "tool result has no matching tool call; no call was invented",
                raw.ref,
            )

    for entry in accepted:
        if entry.resolved_id not in outcomes:
            assert entry.raw.ref is not None
            col.problem(
                "call_without_result",
                "tool call has no tool result; no result was invented",
                entry.raw.ref,
            )

    _build_messages(col, drafts, present)
    _build_usages(col, drafts, present, chosen_by_key, executed_ids)
    _build_delegations(col, context, drafts, chosen_by_key)

    for effect_raw in col.effects:
        if effect_raw.ref is None:
            raise ValueError("ingest adapter produced effects without a source reference")
        if not effect_raw.tools:
            col.problem("missing_effects", "effects record names no valid tools; not imported", effect_raw.ref)
            continue
        at_ms = _time_of(effect_raw.at_ms, effect_raw.ref, col)
        tools = tuple(sorted(set(effect_raw.tools)))
        by_effect_id: dict[str, list[tuple[str, Effect]]] = {}
        for effect in effect_raw.effects:
            if effect.tool not in tools:
                continue
            effect_signature = content_signature(
                {
                    "tool": effect.tool,
                    "call_id": effect.call_id,
                    "idempotency_key": effect.idempotency_key,
                    "fields": effect.fields,
                }
            )
            by_effect_id.setdefault(effect.id, []).append((effect_signature, effect))
        resolved_effects: list[Effect] = []
        for effect_id in sorted(by_effect_id):
            effect_group = by_effect_id[effect_id]
            by_effect_signature: dict[str, list[Effect]] = {}
            for effect_signature, effect in effect_group:
                by_effect_signature.setdefault(effect_signature, []).append(effect)
            unique_effects: list[Effect] = []
            for effect_signature in sorted(by_effect_signature):
                same_effects = by_effect_signature[effect_signature]
                unique_effects.append(same_effects[0])
                for extra_effect in same_effects[1:]:
                    del extra_effect
                    col.problem(
                        "duplicate_record",
                        f"duplicate effect {effect_id!r}; one kept",
                        effect_raw.ref,
                    )
            if len(unique_effects) > 1:
                kept_effect = unique_effects[0]
                for extra_effect in unique_effects[1:]:
                    del extra_effect
                    col.problem(
                        "conflicting_effect",
                        f"effect id {effect_id!r} has conflicting content; one kept",
                        effect_raw.ref,
                    )
            else:
                kept_effect = unique_effects[0]
            resolved_effects.append(kept_effect)
        effects = tuple(replace(e, fields=payload(e.fields).value or {}) for e in resolved_effects)
        if effect_raw.effects and not effects:
            col.problem("missing_effects", "effects record has no valid effects; not imported", effect_raw.ref)
            continue
        try:
            body = EffectsRead(tools, effects)  # type: ignore[arg-type]
        except ContractError as exc:
            col.problem("invalid_effects", f"effects record cannot be built: {exc.message}", effect_raw.ref)
            continue
        signature = content_signature(
            {
                "tools": tools,
                "effects": [
                    {
                        "id": effect.id,
                        "tool": effect.tool,
                        "call_id": effect.call_id,
                        "idempotency_key": effect.idempotency_key,
                        "fields": effect.fields,
                    }
                    for effect in effects
                ],
                "at": at_ms,
            }
        )
        key = "effects:" + sha256_text(signature)[:16]
        if any(draft.stable == key and isinstance(draft.body, EffectsRead) for draft in drafts):
            col.problem("duplicate_record", "duplicate effects record; one kept", effect_raw.ref)
            continue
        present.add(Capability.EFFECTS)
        drafts.append(_Draft(at_ms, at_ms, 70, key, effect_raw.ref, body))

    requests, requests_changed, requests_present = _resolve_requests(col, context)
    if requests_present:
        present.add(Capability.REQUESTS)
    return drafts, requests, requests_changed, present


@dataclass(slots=True)
class _MessageCandidate:
    raw: RawMessage
    ref: Ref
    message_id: str
    role: Role
    content: Any
    content_clipped: bool
    final: bool
    at_ms: int | None
    signature: str


@dataclass(slots=True)
class _UsageCandidate:
    raw: RawUsage
    ref: Ref
    usage_id: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    cost_microusd: int | None
    chosen_ids: tuple[str, ...]
    at_ms: int | None
    signature: str


def _build_messages(
    col: Collector,
    drafts: list[_Draft],
    present: set[Capability],
) -> None:
    candidates: list[_MessageCandidate] = []
    for raw in col.messages:
        assert raw.ref is not None
        if not raw.content_present:
            col.problem("missing_message_content", "message has no content; not imported", raw.ref)
            continue
        try:
            role = raw.role if isinstance(raw.role, Role) else Role(str(raw.role))
        except ValueError:
            col.problem(
                "invalid_role",
                f"message role {raw.role!r} is not user, system or agent; not imported",
                raw.ref,
            )
            continue
        final = bool(raw.final)
        if final and role is not Role.AGENT:
            col.problem("final_not_agent", "only an agent message can be final; stored as not final", raw.ref)
            final = False
        if final and _matches_tool_result(raw.content, drafts):
            col.problem(
                "final_message_is_tool_result",
                "final message equals a tool result; stored as not final",
                raw.ref,
            )
            final = False
        at_ms = _time_of(raw.at_ms, raw.ref, col)
        message_id = (
            raw.message_id
            if isinstance(raw.message_id, str) and raw.message_id.strip()
            else "msg-"
            + sha256_text(
                content_signature({"role": role.value, "content": raw.content, "final": final, "at": at_ms})
            )[:16]
        )
        signature = content_signature(
            {"role": role.value, "content": raw.content, "final": final, "at": at_ms}
        )
        candidates.append(
            _MessageCandidate(
                raw=raw,
                ref=raw.ref,
                message_id=message_id,
                role=role,
                content=raw.content,
                content_clipped=raw.content_clipped,
                final=final,
                at_ms=at_ms,
                signature=signature,
            )
        )

    by_id: dict[str, list[_MessageCandidate]] = {}
    for candidate in candidates:
        by_id.setdefault(candidate.message_id, []).append(candidate)
    resolved: list[_MessageCandidate] = []
    for message_id in sorted(by_id):
        group = by_id[message_id]
        by_signature: dict[str, list[_MessageCandidate]] = {}
        for candidate in group:
            by_signature.setdefault(candidate.signature, []).append(candidate)
        unique: list[_MessageCandidate] = []
        for signature in sorted(by_signature):
            same = sorted(
                by_signature[signature],
                key=lambda item: (item.ref.sha256, item.ref.position.path),
            )
            unique.append(same[0])
            for extra in same[1:]:
                col.problem("duplicate_record", "duplicate message record; one kept", extra.ref)
        if len(unique) > 1:
            unique.sort(key=lambda item: item.signature)
            kept = unique[0]
            for extra in unique[1:]:
                col.problem(
                    "conflicting_message",
                    f"message id {message_id!r} has conflicting content; one kept",
                    extra.ref,
                )
            if any(candidate.final for candidate in unique):
                kept.final = False
        else:
            kept = unique[0]
        resolved.append(kept)

    finals_by_time: dict[int | None, list[_MessageCandidate]] = {}
    for candidate in resolved:
        if candidate.final:
            finals_by_time.setdefault(candidate.at_ms, []).append(candidate)
    for at_ms in sorted(finals_by_time, key=lambda value: (0 if value is None else 1, value or 0)):
        group = finals_by_time[at_ms]
        if len(group) <= 1:
            continue
        ordered = sorted(group, key=lambda item: (item.message_id, item.signature))
        if any(item.signature != ordered[0].signature for item in ordered[1:]):
            for item in ordered:
                item.final = False
            ids = ", ".join(sorted({item.message_id for item in ordered}))
            col.problem(
                "conflicting_final_message",
                f"conflicting final messages at time {at_ms!r}: {ids}",
                ordered[1].ref,
            )

    for candidate in resolved:
        body_payload = checked_payload(
            col,
            candidate.content,
            candidate.content_clipped,
            "content",
            candidate.ref,
        )
        try:
            body = Message(candidate.message_id, candidate.role, body_payload, candidate.final)
        except ContractError as exc:
            col.problem("invalid_message", f"message cannot be built: {exc.message}", candidate.ref)
            continue
        if candidate.final:
            present.add(Capability.FINAL_MESSAGE)
        priority = (
            10
            if candidate.role in (Role.USER, Role.SYSTEM)
            else (65 if candidate.final else 25)
        )
        drafts.append(
            _Draft(
                candidate.at_ms,
                candidate.at_ms,
                priority,
                candidate.message_id,
                candidate.ref,
                body,
            )
        )


def _build_usages(
    col: Collector,
    drafts: list[_Draft],
    present: set[Capability],
    chosen_by_key: dict[str, _AcceptedCall],
    executed_ids: set[str],
) -> None:
    candidates: list[_UsageCandidate] = []
    for raw in col.usages:
        assert raw.ref is not None
        at_ms = _time_of(raw.at_ms, raw.ref, col)
        model = raw.model if isinstance(raw.model, str) and raw.model.strip() else None
        if model is None:
            col.problem("missing_model", "model turn has no model name; stored as 'unknown'", raw.ref)
            model = "unknown"
        chosen_ids: list[str] = []
        for key in raw.child_call_keys:
            entry = chosen_by_key.get(key)
            if entry is not None and entry.body.model_call_id is not None:
                chosen_ids.append(entry.body.model_call_id)
        for call_id in raw.chose:
            if isinstance(call_id, str) and call_id.strip():
                chosen_ids.append(call_id)
        chosen_ids = list(dict.fromkeys(chosen_ids))
        signature = content_signature(
            {
                "model": model,
                "input": raw.input_tokens,
                "output": raw.output_tokens,
                "cached": raw.cached_input_tokens,
                "cost": raw.cost_microusd,
                "chose": chosen_ids,
                "at": at_ms,
            }
        )
        usage_id = (
            raw.usage_id
            if isinstance(raw.usage_id, str) and raw.usage_id.strip()
            else "usage-" + sha256_text(signature)[:16]
        )
        candidates.append(
            _UsageCandidate(
                raw=raw,
                ref=raw.ref,
                usage_id=usage_id,
                model=model,
                input_tokens=raw.input_tokens,
                output_tokens=raw.output_tokens,
                cached_input_tokens=raw.cached_input_tokens,
                cost_microusd=raw.cost_microusd,
                chosen_ids=tuple(chosen_ids),
                at_ms=at_ms,
                signature=signature,
            )
        )

    by_id: dict[str, list[_UsageCandidate]] = {}
    for candidate in candidates:
        by_id.setdefault(candidate.usage_id, []).append(candidate)
    resolved: list[_UsageCandidate] = []
    for usage_id in sorted(by_id):
        group = by_id[usage_id]
        by_signature: dict[str, list[_UsageCandidate]] = {}
        for candidate in group:
            by_signature.setdefault(candidate.signature, []).append(candidate)
        unique: list[_UsageCandidate] = []
        for signature in sorted(by_signature):
            same = sorted(
                by_signature[signature],
                key=lambda item: (item.ref.sha256, item.ref.position.path),
            )
            unique.append(same[0])
            for extra in same[1:]:
                col.problem("duplicate_record", "duplicate model usage record; one kept", extra.ref)
        if len(unique) > 1:
            unique.sort(key=lambda item: item.signature)
            kept = unique[0]
            for extra in unique[1:]:
                col.problem(
                    "conflicting_usage",
                    f"usage id {usage_id!r} has conflicting token counts or content; one kept",
                    extra.ref,
                )
        else:
            kept = unique[0]
        resolved.append(kept)

    for candidate in resolved:
        for chosen_id in candidate.chosen_ids:
            if chosen_id not in executed_ids:
                col.problem(
                    "tool_call_without_span",
                    f"model turn asked for tool call {chosen_id!r}, but no execution span exists",
                    candidate.ref,
                )
        try:
            body = ModelUsage(
                candidate.usage_id,
                candidate.model,
                input_tokens=candidate.input_tokens,
                output_tokens=candidate.output_tokens,
                cached_input_tokens=candidate.cached_input_tokens,
                cost_microusd=candidate.cost_microusd,
                chose=candidate.chosen_ids,
            )
        except ContractError as exc:
            col.problem("invalid_model_usage", f"model usage cannot be built: {exc.message}", candidate.ref)
            continue
        if any(
            value is not None
            for value in (
                candidate.input_tokens,
                candidate.output_tokens,
                candidate.cached_input_tokens,
            )
        ):
            present.add(Capability.TOKENS)
        drafts.append(
            _Draft(
                candidate.at_ms,
                candidate.at_ms,
                20,
                candidate.usage_id,
                candidate.ref,
                body,
            )
        )


@dataclass(slots=True)
class _DelegationCandidate:
    ref: Ref
    child_run_id: str
    child_agent: str
    call_id: str | None
    at_ms: int | None
    signature: str


def _build_delegations(
    col: Collector,
    context: ImportContext,
    drafts: list[_Draft],
    chosen_by_key: dict[str, _AcceptedCall],
) -> None:
    candidates: list[_DelegationCandidate] = []
    for raw in col.delegations:
        assert raw.ref is not None
        if not isinstance(raw.child_agent, str) or not raw.child_agent.strip():
            col.problem("missing_agent_name", "agent span has no agent name; delegation not imported", raw.ref)
            continue
        at_ms = _time_of(raw.at_ms, raw.ref, col)
        call_id = raw.call_id if isinstance(raw.call_id, str) and raw.call_id.strip() else None
        if call_id is None and raw.parent_call_key is not None:
            parent = chosen_by_key.get(raw.parent_call_key)
            if parent is not None:
                call_id = parent.resolved_id
        signature = content_signature(
            {"agent": raw.child_agent, "call_id": call_id, "at": at_ms, "source": raw.child_run_id}
        )
        child_run_id = (
            raw.child_run_id
            if isinstance(raw.child_run_id, str) and raw.child_run_id.strip()
            else f"{context.run.run_id}:agent:{sha256_text(signature)[:16]}"
        )
        candidates.append(
            _DelegationCandidate(
                ref=raw.ref,
                child_run_id=child_run_id,
                child_agent=raw.child_agent,
                call_id=call_id,
                at_ms=at_ms,
                signature=signature,
            )
        )

    by_id: dict[str, list[_DelegationCandidate]] = {}
    for candidate in candidates:
        by_id.setdefault(candidate.child_run_id, []).append(candidate)
    for child_run_id in sorted(by_id):
        group = by_id[child_run_id]
        by_signature: dict[str, list[_DelegationCandidate]] = {}
        for candidate in group:
            by_signature.setdefault(candidate.signature, []).append(candidate)
        unique: list[_DelegationCandidate] = []
        for signature in sorted(by_signature):
            same = sorted(
                by_signature[signature],
                key=lambda item: (item.ref.sha256, item.ref.position.path),
            )
            unique.append(same[0])
            for extra in same[1:]:
                col.problem("duplicate_record", "duplicate delegation record; one kept", extra.ref)
        if len(unique) > 1:
            unique.sort(key=lambda item: (item.signature, item.ref.sha256, item.ref.position.path))
            kept = unique[0]
            for extra in unique[1:]:
                col.problem(
                    "conflicting_delegation",
                    f"delegation child_run_id {child_run_id!r} has conflicting content; one kept",
                    extra.ref,
                )
        else:
            kept = unique[0]
        try:
            body = Delegation(child_run_id, kept.child_agent, kept.call_id)
        except ContractError as exc:
            col.problem("invalid_delegation", f"delegation cannot be built: {exc.message}", kept.ref)
            continue
        drafts.append(_Draft(kept.at_ms, kept.at_ms, 40, child_run_id, kept.ref, body))


def _resolve_requests(
    col: Collector, context: ImportContext
) -> tuple[tuple[Request, ...] | None, bool, bool]:
    if not col.requests_seen and not col.requests:
        return context.run.requests, False, False
    items: dict[str, list[tuple[str, Request, Ref]]] = {}
    for record in col.requests:
        assert record.ref is not None
        for request in record.requests:
            signature = content_signature(
                {
                    "source": request.source,
                    "tool": request.tool,
                    "fields": request.fields,
                    "count": request.count,
                }
            )
            items.setdefault(request.id, []).append((signature, request, record.ref))
    merged: list[Request] = []
    for request_id in sorted(items):
        candidates = sorted(items[request_id], key=lambda item: (item[0], item[2].position.path))
        signature, request, _ = candidates[0]
        for extra_signature, _, extra_ref in candidates[1:]:
            if extra_signature == signature:
                col.problem("duplicate_record", f"duplicate request {request_id!r}; one kept", extra_ref)
            else:
                col.problem(
                    "conflicting_request",
                    f"request {request_id!r} appears with different content; kept deterministic first",
                    extra_ref,
                )
        merged.append(request)
    source_requests = tuple(merged)
    existing = context.run.requests
    if existing is None:
        return source_requests, True, True
    existing_tuple = tuple(existing)
    def _requests_signature(items: tuple[Request, ...]) -> str:
        return content_signature(
            [
                [request.id, request.source, request.tool, request.fields, request.count]
                for request in sorted(items, key=lambda item: item.id)
            ]
        )
    if _requests_signature(existing_tuple) != _requests_signature(source_requests):
        col.problem(
            "requests_conflict",
            "source requests differ from the run context; the run context is kept",
            col.requests[0].ref if col.requests else col.whole_ref,
        )
        return existing_tuple, False, True
    return existing_tuple, False, True


def build(
    col: Collector,
    context: ImportContext,
    format_name: Any,
    reason: str,
) -> ImportResult:
    drafts, requests, requests_changed, present = _build_drafts(col, context)
    run_context = context.run
    if requests_changed:
        try:
            run_context = replace(context.run, requests=requests)
        except ContractError as exc:
            col.problem(
                "invalid_requests",
                f"source requests cannot be used in the run context: {exc.message}",
                col.whole_ref,
            )
            run_context = context.run

    if run_context.requests is not None:
        asked = tuple(replace(r, fields=payload(r.fields).value or {}) for r in run_context.requests)
        run_context = replace(run_context, requests=asked)

    if not drafts and not col.requests_seen:
        if not col.problems:
            col.problem("no_events", "source has no importable events", col.whole_ref)
        report = make_capability_report(format_name, col.supported, col.present)
        problems = _sorted_problems(col.problems)
        return ImportResult(format_name, reason, (), problems, report)

    tool_defs: dict[str, ToolDef] = {}
    for draft in drafts:
        body = draft.body
        if isinstance(body, ToolCall) and body.tool not in tool_defs:
            tool_defs[body.tool] = ToolDef(
                name=body.tool,
                version="unknown",
                input_schema={"type": "object"},
                side_effect=SideEffectKind.UNKNOWN,
            )
    tools = tuple(tool_defs[name] for name in sorted(tool_defs))
    known_times = [draft.at_ms for draft in drafts if draft.at_ms is not None]
    run_at = min(known_times) if known_times else None
    drafts = _ordered_drafts(drafts, col)
    events: list[Event] = []
    try:
        start_body = RunStarted(run_context, tools)
        start_event = Event(
            run_context.org_id,
            run_context.project_id,
            run_context.run_id,
            1,
            run_at,
            start_body,
            source_ref=event_source_ref(col.whole_ref),
        )
    except ContractError as exc:
        col.problem("invalid_run_started", f"run cannot be started: {exc.message}", col.whole_ref)
        report = make_capability_report(format_name, col.supported, set())
        return ImportResult(format_name, reason, (), _sorted_problems(col.problems), report)
    events.append(start_event)
    for draft in drafts:
        try:
            event = Event(
                run_context.org_id,
                run_context.project_id,
                run_context.run_id,
                len(events) + 1,
                draft.at_ms,
                draft.body,
                source_ref=event_source_ref(draft.ref),
            )
        except ContractError as exc:
            col.problem("invalid_event", f"event cannot be built: {exc.message}", draft.ref)
            continue
        events.append(event)

    if any(event.seq != index for index, event in enumerate(events, start=1)):
        rebuilt: list[Event] = []
        for index, event in enumerate(events, start=1):
            rebuilt.append(
                Event(
                    event.org_id,
                    event.project_id,
                    event.run_id,
                    index,
                    event.at_ms,
                    event.body,
                    source_ref=event.source_ref,
                )
            )
        events = rebuilt

    for event in events:
        body = event.body
        if isinstance(body, ToolCall):
            present.add(Capability.TOOL_CALLS)
            if body.idempotency_key is not None:
                present.add(Capability.IDEMPOTENCY_KEYS)
        elif isinstance(body, ToolResult):
            present.add(Capability.RESULTS)
            if body.status is not ResultStatus.OK:
                present.add(Capability.ERRORS)
        elif isinstance(body, ModelUsage):
            if any(
                value is not None
                for value in (body.input_tokens, body.output_tokens, body.cached_input_tokens)
            ):
                present.add(Capability.TOKENS)
        elif isinstance(body, Message) and body.final:
            present.add(Capability.FINAL_MESSAGE)
        elif isinstance(body, EffectsRead):
            present.add(Capability.EFFECTS)
    if col.requests_seen:
        present.add(Capability.REQUESTS)

    capability_report = make_capability_report(format_name, col.supported, present)
    return ImportResult(
        format_name,
        reason,
        tuple(events),
        _sorted_problems(col.problems),
        capability_report,
    )


def _sorted_problems(problems: list[Problem]) -> tuple[Problem, ...]:
    return tuple(
        sorted(
            problems,
            key=lambda item: (
                item.ref.position.line if item.ref.position.line is not None else 0,
                item.ref.position.column if item.ref.position.column is not None else 0,
                item.ref.position.path,
                item.code,
                item.message,
            ),
        )
    )
