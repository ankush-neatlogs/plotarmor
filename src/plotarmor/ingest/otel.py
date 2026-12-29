"""Import OTLP JSON spans that use the OpenTelemetry GenAI semantic conventions."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from plotarmor.contract import MAX_DEPTH, MAX_INT, ContractError, loads
from plotarmor.schema import ResultStatus, Role

from .model import (
    Collector,
    RawCall,
    RawDelegation,
    RawMessage,
    RawResult,
    RawUsage,
    contains_clipped_marker,
    content_signature,
    is_simulated_record,
    maybe_embedded_json,
    ns_to_ms,
    parse_int,
    parse_metric,
    parse_otlp_ns,
    record_trace_ids,
)
from .source import JsonDepthError, SourceText, json_spans, raw_ref, sha256_text
from .types import Capability, Ref

_OTLP_KEYS = ("resourceSpans", "resource_spans")
_ARGUMENT_KEYS = ("gen_ai.tool.call.arguments", "gen_ai.tool.arguments")
_RESULT_KEYS = ("gen_ai.tool.call.result", "gen_ai.tool.result", "gen_ai.tool.call.output", "gen_ai.tool.output")
_SCOPE_KEYS = (
    "scopeSpans",
    "scope_spans",
    "instrumentationLibrarySpans",
    "instrumentation_library_spans",
)
_TOOL_OPS = {"execute_tool", "tool", "tool_call", "tool_execution"}
_MODEL_OPS = {
    "chat",
    "text_completion",
    "embeddings",
    "embedding",
    "generate_content",
    "generate",
    "completion",
    "invoke_model",
    "model",
}
_AGENT_OPS = {"invoke_agent", "create_agent", "agent", "invoke-agent"}
_ROLE_MAP = {
    "user": Role.USER,
    "human": Role.USER,
    "system": Role.SYSTEM,
    "developer": Role.SYSTEM,
    "assistant": Role.AGENT,
    "model": Role.AGENT,
    "agent": Role.AGENT,
}
_INVALID = object()


def _get(obj: dict[str, Any], *names: str) -> tuple[str | None, Any]:
    for name in names:
        if name in obj:
            return name, obj[name]
    return None, None


def _nonempty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _clipped_flag(attrs: dict[str, Any]) -> bool:
    for key in ("plotarmor.clipped", "clipped", "truncated", "gen_ai.content.truncated"):
        value = attrs.get(key)
        if value is True:
            return True
        if isinstance(value, str) and value.strip().lower() in {"true", "yes", "1"}:
            return True
    return False


def _ref_for(source: SourceText, spans: dict[str, tuple[int, int]], path: str) -> Ref:
    span = spans.get(path)
    if span is None:
        return source.ref.with_path(path.removeprefix("$."))
    return raw_ref(source.text, spans, path, source)


def _any_value(value: Any, ref: Ref, col: Collector, depth: int = 0) -> Any:
    if depth > MAX_DEPTH:
        col.problem("too_deep", "attribute value is nested more than 100 levels deep; ignored", ref)
        return _INVALID
    if not isinstance(value, dict):
        col.problem("malformed_attribute", "attribute value must be an object", ref)
        return _INVALID
    if not value:
        return None
    for names, kind in (
        (("stringValue", "string_value"), "string"),
        (("boolValue", "bool_value"), "bool"),
        (("intValue", "int_value"), "int"),
        (("doubleValue", "double_value"), "double"),
        (("bytesValue", "bytes_value"), "bytes"),
    ):
        for name in names:
            if name in value:
                raw = value[name]
                if kind == "string":
                    if isinstance(raw, str):
                        return raw
                    col.problem("malformed_attribute", f"attribute {name} must be text", ref)
                    return _INVALID
                if kind == "bool":
                    if isinstance(raw, bool):
                        return raw
                    col.problem("malformed_attribute", f"attribute {name} must be true or false", ref)
                    return _INVALID
                if kind == "int":
                    number, error = parse_int(raw, minimum=-(2**53 - 1))
                    if error or number is None:
                        col.problem("malformed_attribute", f"attribute {name} {error or 'is invalid'}", ref)
                        return _INVALID
                    return number
                if kind == "double":
                    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
                        col.problem("malformed_attribute", f"attribute {name} must be finite", ref)
                        return _INVALID
                    return float(raw)
                if isinstance(raw, str):
                    return raw
                col.problem("malformed_attribute", f"attribute {name} must be text", ref)
                return _INVALID
    for name in ("arrayValue", "array_value"):
        if name in value:
            inner = value[name]
            values = inner.get("values") if isinstance(inner, dict) else None
            if values is None:
                return []
            if not isinstance(values, list):
                col.problem("malformed_attribute", "arrayValue.values must be a list", ref)
                return _INVALID
            out = []
            for index, item in enumerate(values):
                parsed = _any_value(item, ref.with_path(f"{name}.values[{index}]"), col, depth + 1)
                if parsed is not _INVALID:
                    out.append(parsed)
            return out
    for name in ("kvlistValue", "kvlist_value"):
        if name in value:
            inner = value[name]
            values = inner.get("values") if isinstance(inner, dict) else None
            if not isinstance(values, list):
                col.problem("malformed_attribute", "kvlistValue.values must be a list", ref)
                return _INVALID
            mapping: dict[str, Any] = {}
            for index, item in enumerate(values):
                if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                    col.problem("malformed_attribute", "attribute list entry needs a text key", ref)
                    continue
                parsed = _any_value(item.get("value"), ref.with_path(f"{name}.values[{index}]"), col, depth + 1)
                if parsed is not _INVALID:
                    mapping[item["key"]] = parsed
            return mapping
    col.problem("malformed_attribute", "attribute value has an unknown shape", ref)
    return _INVALID


def _attributes(raw: Any, ref: Ref, col: Collector) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        out: dict[str, Any] = {}
        for key, value in raw.items():
            if isinstance(value, dict) and any(
                name in value
                for name in (
                    "stringValue",
                    "boolValue",
                    "intValue",
                    "doubleValue",
                    "arrayValue",
                    "kvlistValue",
                    "bytesValue",
                    "string_value",
                    "bool_value",
                    "int_value",
                    "double_value",
                )
            ):
                parsed = _any_value(value, ref.with_path(f"attributes.{key}"), col)
            else:
                parsed = value
            if parsed is not _INVALID:
                out[str(key)] = parsed
        return out
    if not isinstance(raw, list):
        col.problem("malformed_attribute", "attributes must be a list", ref.with_path("attributes"))
        return {}
    out = {}
    for index, item in enumerate(raw):
        item_ref = ref.with_path(f"attributes[{index}]")
        if not isinstance(item, dict):
            col.problem("malformed_attribute", "attribute entry must be an object", item_ref)
            continue
        key = item.get("key")
        if not isinstance(key, str) or not key.strip():
            col.problem("malformed_attribute", "attribute entry needs a text key", item_ref)
            continue
        if "value" not in item:
            out[key] = None
            continue
        parsed = _any_value(item["value"], item_ref.with_path("value"), col)
        if parsed is not _INVALID:
            out[key] = parsed
    return out


def _first_attr(attrs: dict[str, Any], *names: str) -> tuple[str | None, Any]:
    for name in names:
        if name in attrs:
            return name, attrs[name]
    return None, None


def _alias_marked(value: Any) -> bool:
    if contains_clipped_marker(value):
        return True
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return contains_clipped_marker(loads(value))
        except ContractError:
            return False
    return False


def _alias_value(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return loads(value)
        except ContractError:
            return value
    return value


@dataclass(slots=True)
class _ToolPayload:
    key: str | None = None
    raw: Any = None
    present: bool = False
    marked: bool = False
    conflict: bool = False
    keys: tuple[str, ...] = ()


def _normalize_tool_payload(attrs: dict[str, Any], names: tuple[str, ...]) -> _ToolPayload:
    keys = tuple(name for name in names if name in attrs)
    if not keys:
        return _ToolPayload()
    first = keys[0]
    signature = content_signature(_alias_value(attrs[first]))
    marked = False
    conflict = False
    for name in keys:
        value = attrs[name]
        if _alias_marked(value):
            marked = True
        if content_signature(_alias_value(value)) != signature:
            conflict = True
    return _ToolPayload(
        key=first,
        raw=attrs[first],
        present=True,
        marked=marked,
        conflict=conflict,
        keys=keys,
    )


def _event_attrs(event: Any, ref: Ref, col: Collector) -> dict[str, Any]:
    if not isinstance(event, dict):
        col.problem("malformed_event", "span event must be an object", ref)
        return {}
    return _attributes(event.get("attributes"), ref, col)


@dataclass(slots=True)
class _SpanEntry:
    span: dict[str, Any]
    ref: Ref
    path: str
    trace_id: str | None
    span_id: str | None
    parent_id: str | None
    span_key: str = ""
    signature: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)
    kind: str = "unknown"
    parent_key: str | None = None
    parent_kind: str | None = None
    start_ns: int | None = None
    end_ns: int | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    clipped: bool = False
    arguments: _ToolPayload = field(default_factory=_ToolPayload)
    result: _ToolPayload = field(default_factory=_ToolPayload)

    def ambiguous(self) -> bool:
        return self.kind == "tool" and (self.arguments.conflict or self.result.conflict)

    def clipped_payloads(self) -> tuple[bool, bool]:
        # Selection and import use the same normalized payloads.
        if self.clipped:
            return True, True
        return self.arguments.marked, self.result.marked

    def copy_order(self) -> tuple[bool, bool, int, str]:
        # Keep a non-ambiguous copy with the less complete evidence and its own source.
        args, result = self.clipped_payloads()
        return self.ambiguous(), not self.clipped, -(int(args) + int(result)), self.signature


def _time_field(span: dict[str, Any], names: tuple[str, ...], ref: Ref, col: Collector) -> int | None:
    for name in names:
        if name in span and span[name] is not None:
            nanoseconds, error = parse_otlp_ns(span[name])
            if error or nanoseconds is None:
                col.problem("invalid_timestamp", f"{name} {error or 'is invalid'}; ignored", ref.with_path(name))
                return None
            if ns_to_ms(nanoseconds) is None:
                col.problem("invalid_timestamp", f"{name} is out of range; ignored", ref.with_path(name))
                return None
            return nanoseconds
    return None


def _status_info(span: dict[str, Any]) -> tuple[bool, bool, str]:
    status = span.get("status")
    if not isinstance(status, dict):
        return False, False, ""
    code = status.get("code")
    message = _nonempty_str(status.get("message")) or ""
    error = False
    ok = False
    if isinstance(code, bool):
        pass
    elif isinstance(code, int):
        error = code == 2
        ok = code == 1
    elif isinstance(code, str):
        upper = code.strip().upper()
        if upper in ("2", "STATUS_CODE_ERROR", "ERROR"):
            error = True
        elif upper in ("1", "STATUS_CODE_OK", "OK"):
            ok = True
    return error, ok, message


def _classify(attrs: dict[str, Any], op: str | None) -> str:
    tool_name, _ = _first_attr(attrs, "gen_ai.tool.name", "gen_ai.tool.call.name")
    has_agent = any(key in attrs for key in ("gen_ai.agent.name", "gen_ai.agent.id"))
    has_model = any(
        key in attrs
        for key in (
            "gen_ai.request.model",
            "gen_ai.response.model",
            "gen_ai.model",
            "gen_ai.usage.input_tokens",
            "gen_ai.usage.output_tokens",
        )
    ) or any(key.startswith("gen_ai.usage.") for key in attrs)
    if op in _AGENT_OPS or (has_agent and op not in _TOOL_OPS and op not in _MODEL_OPS and tool_name is None):
        return "agent"
    if (
        op in _TOOL_OPS
        or tool_name is not None
        or ("gen_ai.tool.call.id" in attrs and op not in _MODEL_OPS and not has_agent)
    ):
        return "tool"
    if op in _MODEL_OPS or has_model:
        return "model"
    return "unknown"


def _parse_embedded_field(value: Any, field_name: str, ref: Ref, col: Collector) -> Any:
    return maybe_embedded_json(value, field_name, ref, col)


def _message_content(item: dict[str, Any]) -> Any:
    if "content" in item:
        return item["content"]
    if "parts" in item:
        return item["parts"]
    return _INVALID


def _parse_message_object(
    item: Any,
    message_id: str,
    at_ms: int | None,
    ref: Ref,
    col: Collector,
    clipped: bool = False,
) -> RawMessage | None:
    if not isinstance(item, dict):
        col.problem("malformed_message", "message must be an object", ref)
        return None
    raw_role = item.get("role")
    role_text = raw_role.lower() if isinstance(raw_role, str) else ""
    role = _ROLE_MAP.get(role_text)
    if role is None:
        col.problem(
            "invalid_role",
            f"message role {raw_role!r} is not supported; message not imported",
            ref,
        )
        return None
    content = _message_content(item)
    if content is _INVALID:
        col.problem("missing_message_content", "message has no content or parts; not imported", ref)
        return None
    marker = contains_clipped_marker(content)
    if marker and not clipped:
        col.problem("clipped_value", "message content contains a clipping marker", ref)
    return RawMessage(
        message_id=_nonempty_str(item.get("id")) or message_id,
        role=role.value,
        content=content,
        content_present=True,
        content_clipped=clipped or marker,
        final=False,
        at_ms=at_ms,
        ref=ref,
    )


_TOOL_CALL_TYPES = {"tool_call", "tool_use", "function_call", "function"}


def _collect_tool_call_ids(value: Any) -> list[str]:
    found: list[str] = []
    for part in value if isinstance(value, list) else [value]:
        if not isinstance(part, dict):
            continue
        kind = part.get("type") or part.get("kind")
        if not isinstance(kind, str) or kind.strip().lower() not in _TOOL_CALL_TYPES:
            continue
        raw_id = part.get("id") or part.get("tool_call_id") or part.get("call_id")
        if isinstance(raw_id, str) and raw_id.strip():
            found.append(raw_id.strip())
    return found


def _parse_messages_value(
    value: Any,
    direction: str,
    span_key: str,
    at_ms: int | None,
    field_name: str,
    ref: Ref,
    col: Collector,
    clipped: bool = False,
) -> tuple[list[RawMessage], list[str]]:
    value = _parse_embedded_field(value, field_name, ref, col)
    tool_ids: list[str] = []
    if isinstance(value, dict):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        col.problem("malformed_message", f"{field_name} must be a list of messages", ref.with_path(field_name))
        return [], tool_ids
    out: list[RawMessage] = []
    for index, item in enumerate(items):
        message = _parse_message_object(
            item,
            f"{span_key}:{direction}:{index}",
            at_ms,
            ref.with_path(f"{field_name}[{index}]"),
            col,
            clipped,
        )
        if message is not None:
            out.append(message)
        if direction == "output" and isinstance(item, dict):
            role = item.get("role")
            if isinstance(role, str) and _ROLE_MAP.get(role.lower()) is Role.AGENT:
                for name in ("content", "parts", "tool_calls"):
                    tool_ids.extend(_collect_tool_call_ids(item.get(name)))
    return out, tool_ids


def _event_time(event: dict[str, Any], ref: Ref, col: Collector) -> int | None:
    name, _ = _get(event, "timeUnixNano", "time_unix_nano")
    if name is None or event.get(name) is None:
        return None
    nanoseconds, error = parse_otlp_ns(event[name])
    if error or nanoseconds is None:
        col.problem("invalid_timestamp", f"event {name} {error or 'is invalid'}; ignored", ref.with_path(name))
        return None
    return ns_to_ms(nanoseconds)


def _span_messages(entry: _SpanEntry, col: Collector) -> list[str]:
    attrs = entry.attrs
    raw_events = entry.span.get("events")
    chosen_ids: list[str] = []
    name, value = _first_attr(attrs, "gen_ai.input.messages", "gen_ai.input_messages")
    if name is not None:
        messages, _ = _parse_messages_value(
            value,
            "input",
            entry.span_key,
            entry.start_ms,
            name,
            entry.ref,
            col,
            entry.clipped,
        )
        col.messages.extend(messages)
    name, value = _first_attr(attrs, "gen_ai.output.messages", "gen_ai.output_messages")
    if name is not None:
        at_ms = entry.end_ms
        messages, tool_ids = _parse_messages_value(
            value,
            "output",
            entry.span_key,
            at_ms,
            name,
            entry.ref,
            col,
            entry.clipped,
        )
        col.messages.extend(messages)
        chosen_ids.extend(tool_ids)
    if raw_events is None:
        return list(dict.fromkeys(chosen_ids))
    if not isinstance(raw_events, list):
        col.problem("malformed_event", "span events must be a list", entry.ref.with_path("events"))
        return list(dict.fromkeys(chosen_ids))
    for index, event in enumerate(raw_events):
        event_ref = entry.ref.with_path(f"events[{index}]")
        if not isinstance(event, dict):
            col.problem("malformed_event", "span event must be an object", event_ref)
            continue
        event_name = event.get("name")
        if not isinstance(event_name, str):
            continue
        role = None
        if event_name == "gen_ai.user.message":
            role = Role.USER
        elif event_name == "gen_ai.system.message":
            role = Role.SYSTEM
        elif event_name in ("gen_ai.assistant.message", "gen_ai.choice"):
            role = Role.AGENT
        elif event_name == "gen_ai.tool.message":
            col.problem(
                "unsupported_message_role",
                "tool message events have no PlotArmor message role; not imported",
                event_ref,
            )
            continue
        if role is None:
            continue
        event_attrs = _event_attrs(event, event_ref, col)
        content_name, content = _first_attr(event_attrs, "content", "message", "body")
        if content_name is None:
            col.problem("missing_message_content", "message event has no content; not imported", event_ref)
            continue
        if isinstance(content, dict) and "content" in content:
            item = content
            content = item["content"]
        else:
            item = {"role": role.value, "content": content}
        marker = contains_clipped_marker(content)
        if marker and not entry.clipped:
            col.problem("clipped_value", "message content contains a clipping marker", event_ref)
        at_ms = _event_time(event, event_ref, col)
        if role is Role.AGENT:
            chosen_ids.extend(_collect_tool_call_ids(content))
        col.messages.append(
            RawMessage(
                message_id=f"{entry.span_key}:event:{index}",
                role=role.value,
                content=content,
                content_present=True,
                content_clipped=entry.clipped or marker,
                final=False,
                at_ms=at_ms,
                ref=event_ref,
            )
        )
    return list(dict.fromkeys(chosen_ids))


def _error_from_span(
    entry: _SpanEntry,
    span_status_error: bool,
    status_message: str,
    col: Collector,
) -> tuple[bool, str, str, bool]:
    attrs = entry.attrs
    code_name, raw_code = _first_attr(attrs, "error.type", "error.code")
    message_name, raw_message = _first_attr(attrs, "error.message", "exception.message")
    code = raw_code if isinstance(raw_code, str) and raw_code.strip() else ""
    message = raw_message if isinstance(raw_message, str) and raw_message.strip() else ""
    if not message and status_message:
        message = status_message
    extra = attrs.get("gen_ai.tool.call.error")
    if isinstance(extra, dict):
        if not code and isinstance(extra.get("code"), str):
            code = extra["code"]
        if isinstance(extra.get("message"), str) and extra["message"].strip():
            message = extra["message"]
    elif isinstance(extra, str) and extra.strip() and not message:
        message = extra
    exception_found = False
    raw_events = entry.span.get("events")
    if isinstance(raw_events, list):
        for index, event in enumerate(raw_events):
            if not isinstance(event, dict) or event.get("name") != "exception":
                continue
            exception_found = True
            event_ref = entry.ref.with_path(f"events[{index}]")
            event_attrs = _event_attrs(event, event_ref, col)
            _, exception_type = _first_attr(event_attrs, "exception.type")
            _, exception_message = _first_attr(event_attrs, "exception.message")
            if not code and isinstance(exception_type, str):
                code = exception_type
            if not message and isinstance(exception_message, str):
                message = exception_message
    failed = span_status_error or exception_found or bool(code) or bool(message)
    if contains_clipped_marker(code) or contains_clipped_marker(message):
        col.problem("clipped_value", "error text contains a clipping marker", entry.ref)
    if code_name is not None and raw_code is not None and not isinstance(raw_code, str):
        col.problem("invalid_error", f"{code_name} must be text", entry.ref.with_path(code_name))
    if message_name is not None and raw_message is not None and not isinstance(raw_message, str):
        col.problem("invalid_error", f"{message_name} must be text", entry.ref.with_path(message_name))
    return failed, code, message, exception_found


def _result_status(failed: bool, code: str) -> ResultStatus:
    lowered = code.strip().lower()
    if not failed:
        return ResultStatus.OK
    if lowered in {"cancelled", "canceled", "context_cancelled", "context_canceled"}:
        return ResultStatus.CANCELLED
    if lowered in {
        "refused",
        "refuse_conflict",
        "refuse_uncertain",
        "refuse_done",
        "refuse_limit",
        "refuse_not_requested",
        "refuse_tool",
        "requests_unknown",
        "shield_failed",
    }:
        return ResultStatus.REFUSED
    if "timeout" in lowered or lowered in {"deadline_exceeded", "deadlineexceeded"}:
        return ResultStatus.TIMEOUT
    return ResultStatus.ERROR


def _parse_usage_attr(
    attrs: dict[str, Any],
    names: tuple[str, ...],
    ref: Ref,
    col: Collector,
    label: str,
) -> int | None:
    name, value = _first_attr(attrs, *names)
    if name is None or value is None:
        return None
    number, error = parse_metric(value)
    if error is not None:
        col.problem("invalid_token_count", f"{label} {error or 'is invalid'}; treated as unknown", ref.with_path(name))
        return None
    return number


def read_otel(source: SourceText, context: Any) -> Collector:
    col = Collector(source.source_name, source.ref)
    col.supported = {
        Capability.TOOL_CALLS,
        Capability.RESULTS,
        Capability.ERRORS,
        Capability.TIMINGS,
        Capability.TOKENS,
    }
    try:
        document = loads(source.text)
    except ContractError as exc:
        col.problem(
            "malformed_json",
            f"OTLP document is not valid JSON: {exc.message.removeprefix('not valid JSON: ')}",
            source.ref,
        )
        return col
    if not isinstance(document, dict):
        col.problem("malformed_otlp", "OTLP root must be an object", source.ref)
        return col
    root_key = next((key for key in _OTLP_KEYS if key in document), None)
    if root_key is None:
        col.problem("malformed_otlp", "OTLP root has no resourceSpans", source.ref)
        return col
    resource_spans = document[root_key]
    if not isinstance(resource_spans, list):
        col.problem("malformed_otlp", "resourceSpans must be a list", source.ref)
        return col
    try:
        spans_map = json_spans(source.text)
    except JsonDepthError as exc:
        spans_map = {}
        col.problem("too_deep", f"{exc}; source references use the whole source", source.ref)

    entries: list[_SpanEntry] = []
    for rs_index, resource_span in enumerate(resource_spans):
        rs_path = f"$.{root_key}[{rs_index}]"
        rs_ref = _ref_for(source, spans_map, rs_path)
        if not isinstance(resource_span, dict):
            col.problem("malformed_otlp", "resourceSpans entry must be an object", rs_ref)
            continue
        scope_key = next((key for key in _SCOPE_KEYS if key in resource_span), None)
        if scope_key is None:
            col.problem("malformed_otlp", "resourceSpans entry has no scopeSpans", rs_ref)
            continue
        scope_spans = resource_span[scope_key]
        if not isinstance(scope_spans, list):
            col.problem("malformed_otlp", "scopeSpans must be a list", rs_ref.with_path(scope_key))
            continue
        for scope_index, scope_span in enumerate(scope_spans):
            scope_path = f"{rs_path}.{scope_key}[{scope_index}]"
            scope_ref = _ref_for(source, spans_map, scope_path)
            if not isinstance(scope_span, dict):
                col.problem("malformed_otlp", "scopeSpans entry must be an object", scope_ref)
                continue
            raw_spans = scope_span.get("spans")
            if raw_spans is None:
                col.problem("malformed_otlp", "scopeSpans entry has no spans", scope_ref)
                continue
            if not isinstance(raw_spans, list):
                col.problem("malformed_otlp", "spans must be a list", scope_ref.with_path("spans"))
                continue
            for span_index, span in enumerate(raw_spans):
                path = f"{scope_path}.spans[{span_index}]"
                ref = _ref_for(source, spans_map, path)
                if not isinstance(span, dict):
                    col.problem("malformed_span", "span must be an object", ref)
                    continue
                traces = record_trace_ids(span)
                if len(traces) > 1:
                    col.problem("conflicting_trace_id", "span has conflicting trace ids; not imported", ref)
                    continue
                trace_id = next(iter(traces), None)
                _, span_raw = _get(span, "spanId", "span_id")
                _, parent_raw = _get(span, "parentSpanId", "parent_span_id")
                span_id = _nonempty_str(span_raw)
                parent_id = _nonempty_str(parent_raw)
                entry = _SpanEntry(
                    span=span,
                    ref=ref,
                    path=path,
                    trace_id=trace_id,
                    span_id=span_id,
                    parent_id=parent_id,
                    signature=content_signature(span),
                )
                entries.append(entry)

    selected = col.select_trace(
        [(entry.trace_id, entry.ref, entry) for entry in entries], context.trace_id, require_id=True
    )
    grouped: dict[Any, list[_SpanEntry]] = {}
    for _, entry in selected:
        entry.attrs = _attributes(entry.span.get("attributes"), entry.ref, col)
        entry.clipped = _clipped_flag(entry.attrs)
        _, operation_raw = _first_attr(entry.attrs, "gen_ai.operation.name", "gen_ai.operation")
        operation = operation_raw.lower() if isinstance(operation_raw, str) else None
        entry.kind = _classify(entry.attrs, operation)
        entry.arguments = _normalize_tool_payload(entry.attrs, _ARGUMENT_KEYS)
        entry.result = _normalize_tool_payload(entry.attrs, _RESULT_KEYS)
        if entry.kind == "tool":
            for field_name, payload in (("arguments", entry.arguments), ("result", entry.result)):
                if payload.conflict:
                    aliases = ", ".join(payload.keys)
                    col.problem(
                        "conflicting_tool_payload",
                        f"tool {field_name} aliases disagree ({aliases}); span is not imported",
                        entry.ref.with_path(field_name),
                    )
        if entry.span_id is not None:
            identity: Any = ("id", entry.trace_id or "", entry.span_id)
        else:
            identity = ("content", entry.signature)
        grouped.setdefault(identity, []).append(entry)
    entries = []
    for identity in sorted(grouped, key=repr):
        group = grouped[identity]
        if len(group) > 1:
            group.sort(key=_SpanEntry.copy_order)
        first = group[0]
        if first.ambiguous():
            continue
        if len(group) > 1:
            usable = [item for item in group if not item.ambiguous()]
            needed_args = any(item.clipped_payloads()[0] for item in usable)
            needed_result = any(item.clipped_payloads()[1] for item in usable)
            kept_args, kept_result = first.clipped_payloads()
            if (needed_args and not kept_args) or (needed_result and not kept_result):
                for item in group:
                    col.problem(
                        "conflicting_duplicate_span",
                        "span copies have clipped evidence in different tool payloads; no copy is imported",
                        item.ref,
                    )
                continue
        entries.append(first)
        for extra in group[1:]:
            if extra.signature == first.signature:
                col.problem("duplicate_span", "duplicate span with the same content; one kept", extra.ref)
            else:
                col.problem(
                    "conflicting_duplicate_span",
                    "span id appears with different content; kept deterministic first",
                    extra.ref,
                )

    for entry in entries:
        operation_name, operation_raw = _first_attr(entry.attrs, "gen_ai.operation.name", "gen_ai.operation")
        operation = operation_raw.lower() if isinstance(operation_raw, str) else None
        if operation_name is not None and operation_raw is not None and not isinstance(operation_raw, str):
            col.problem("invalid_operation", f"{operation_name} must be text", entry.ref.with_path(operation_name))
        entry.kind = _classify(entry.attrs, operation)
        if entry.clipped:
            col.problem("clipped_value", "span is marked clipped or truncated; payloads are clipped", entry.ref)
        entry.start_ns = _time_field(entry.span, ("startTimeUnixNano", "start_time_unix_nano"), entry.ref, col)
        entry.end_ns = _time_field(entry.span, ("endTimeUnixNano", "end_time_unix_nano"), entry.ref, col)
        entry.start_ms = ns_to_ms(entry.start_ns) if entry.start_ns is not None else None
        entry.end_ms = ns_to_ms(entry.end_ns) if entry.end_ns is not None else None
        if entry.span_id is None:
            col.problem("missing_span_id", "span has no spanId; deterministic identity used", entry.ref)
            entry.span_key = "span:anon:" + sha256_text(entry.signature)[:16]
        else:
            entry.span_key = f"span:{entry.trace_id or ''}:{entry.span_id}"
        if entry.kind == "unknown":
            col.problem(
                "unknown_span",
                "span has no GenAI operation, tool, model or agent attributes; not imported",
                entry.ref,
            )

    by_span_id: dict[str, list[_SpanEntry]] = {}
    for entry in entries:
        if entry.span_id is not None:
            by_span_id.setdefault(entry.span_id, []).append(entry)
    for entry in entries:
        if entry.parent_id is None:
            entry.parent_key = None
            continue
        if entry.span_id is not None and entry.parent_id == entry.span_id:
            col.problem("invalid_parent", "span is its own parent; treated as a root", entry.ref)
            continue
        candidates = by_span_id.get(entry.parent_id, [])
        if entry.trace_id is not None:
            candidates = [item for item in candidates if item.trace_id == entry.trace_id]
        if not candidates:
            col.problem(
                "missing_parent",
                f"parent span {entry.parent_id!r} is not in the source",
                entry.ref,
            )
            continue
        parent = sorted(candidates, key=lambda item: item.span_key)[0]
        entry.parent_key = parent.span_key
        entry.parent_kind = parent.kind

    by_key = {entry.span_key: entry for entry in entries}
    children_by_parent: dict[str, list[str]] = {}
    for entry in entries:
        if entry.parent_key is not None and entry.kind == "tool":
            children_by_parent.setdefault(entry.parent_key, []).append(entry.span_key)

    primary_agent_keys: set[str] = set()
    delegation_agent_keys: set[str] = set()
    for entry in entries:
        if entry.kind != "agent":
            continue
        ancestor = entry.parent_key
        seen: set[str] = set()
        nested = False
        while ancestor is not None and ancestor not in seen:
            seen.add(ancestor)
            parent_entry = by_key.get(ancestor)
            if parent_entry is None:
                break
            if parent_entry.kind == "agent":
                nested = True
                break
            ancestor = parent_entry.parent_key
        if nested:
            delegation_agent_keys.add(entry.span_key)
        else:
            primary_agent_keys.add(entry.span_key)

    for entry in entries:
        if entry.kind == "tool":
            _process_tool(entry, col)
        elif entry.kind == "model":
            chosen_ids = _span_messages(entry, col)
            _process_model(entry, col, children_by_parent, chosen_ids)
        elif entry.kind == "agent":
            if entry.span_key in delegation_agent_keys:
                _process_agent_delegation(entry, context, col)
            _span_messages(entry, col)
    return col


def _process_tool(entry: _SpanEntry, col: Collector) -> None:
    attrs = entry.attrs
    if is_simulated_record(attrs):
        col.problem(
            "simulated_tool_call",
            "tool call is marked simulated or replayed; not imported as a real call",
            entry.ref,
        )
        return
    tool = _nonempty_str(attrs.get("gen_ai.tool.name")) or _nonempty_str(attrs.get("gen_ai.tool.call.name"))
    args_payload = entry.arguments
    arguments_present = args_payload.present
    arguments: Any = None
    arguments_clipped = entry.clipped or args_payload.marked
    if arguments_present:
        arguments = _parse_embedded_field(args_payload.raw, args_payload.key or "arguments", entry.ref, col)
        if args_payload.marked and not entry.clipped:
            col.problem(
                "clipped_value",
                "tool arguments contain a clipping marker",
                entry.ref.with_path("arguments"),
            )
    call_id_key, call_id_raw = _first_attr(attrs, "gen_ai.tool.call.id")
    raw_call_id = _nonempty_str(call_id_raw) if isinstance(call_id_raw, str) else None
    del call_id_key
    tool_version_key, tool_version_raw = _first_attr(attrs, "gen_ai.tool.version")
    tool_version = _nonempty_str(tool_version_raw)
    if tool_version_key is not None and tool_version_raw is not None and not isinstance(tool_version_raw, str):
        col.problem("invalid_tool_version", f"{tool_version_key} must be text", entry.ref.with_path(tool_version_key))
    if contains_clipped_marker(tool):
        col.problem("clipped_value", "tool name contains a clipping marker", entry.ref)
    call = RawCall(
        key=entry.span_key,
        call_id=raw_call_id,
        tool=tool,
        tool_version=tool_version,
        arguments=arguments,
        arguments_present=arguments_present,
        arguments_clipped=arguments_clipped,
        idempotency_key=None,
        model_call_id=raw_call_id,
        retry_of=None,
        at_ms=entry.start_ms,
        ref=entry.ref,
    )
    col.calls.append(call)

    if entry.end_ns is None:
        col.problem(
            "partial_span",
            "tool span has no end time; no tool result is imported",
            entry.ref,
        )
        return
    span_status_error, span_status_ok, status_message = _status_info(entry.span)
    result_payload = entry.result
    result_key_name = result_payload.key
    failed, error_code, error_message, exception_found = _error_from_span(entry, span_status_error, status_message, col)
    if span_status_ok and exception_found and not span_status_error:
        col.problem(
            "conflicting_span_outcome",
            "span status is OK but it has an exception event; the result is kept and the exception is not imported",
            entry.ref,
        )
        if result_key_name is not None:
            failed = False
    duration_ms: int | None = None
    end_ms = entry.end_ms
    if entry.start_ns is not None:
        if entry.end_ns < entry.start_ns:
            col.problem(
                "clock_backwards",
                "span end time is before start time; duration_ms is null",
                entry.ref,
            )
        else:
            difference = (entry.end_ns - entry.start_ns) // 1_000_000
            if difference > MAX_INT:
                col.problem("invalid_duration", "span duration is out of range", entry.ref)
            else:
                duration_ms = difference
    if not failed:
        if result_key_name is None:
            col.problem(
                "missing_tool_result",
                "tool span ended without a result attribute; result not imported",
                entry.ref,
            )
            return
        result_value = _parse_embedded_field(result_payload.raw, result_key_name or "result", entry.ref, col)
        result_clipped = entry.clipped or result_payload.marked
        if result_payload.marked and not entry.clipped:
            col.problem(
                "clipped_value",
                "tool result contains a clipping marker",
                entry.ref.with_path("result"),
            )
        col.results.append(
            RawResult(
                call_key=entry.span_key,
                call_id=raw_call_id,
                status=ResultStatus.OK,
                result=result_value,
                result_present=True,
                result_clipped=result_clipped,
                duration_ms=duration_ms,
                at_ms=end_ms,
                ref=entry.ref,
            )
        )
        return
    status = _result_status(True, error_code)
    col.results.append(
        RawResult(
            call_key=entry.span_key,
            call_id=raw_call_id,
            status=status,
            result=None,
            result_present=False,
            error_code=error_code,
            error_message=error_message,
            duration_ms=duration_ms,
            at_ms=end_ms,
            ref=entry.ref,
        )
    )


def _process_model(
    entry: _SpanEntry,
    col: Collector,
    children_by_parent: dict[str, list[str]],
    chosen_ids: list[str],
) -> None:
    attrs = entry.attrs
    model_name, model_raw = _first_attr(attrs, "gen_ai.response.model", "gen_ai.request.model", "gen_ai.model")
    model = _nonempty_str(model_raw)
    if model_name is not None and model_raw is not None and not isinstance(model_raw, str):
        col.problem("invalid_model", f"{model_name} must be text", entry.ref.with_path(model_name))
        model = None
    input_tokens = _parse_usage_attr(
        attrs,
        ("gen_ai.usage.input_tokens", "gen_ai.usage.input.token_count"),
        entry.ref,
        col,
        "input token count",
    )
    output_tokens = _parse_usage_attr(
        attrs,
        ("gen_ai.usage.output_tokens", "gen_ai.usage.output.token_count"),
        entry.ref,
        col,
        "output token count",
    )
    cached_tokens = _parse_usage_attr(
        attrs,
        (
            "gen_ai.usage.cached_input_tokens",
            "gen_ai.usage.cache_read.input_tokens",
            "gen_ai.usage.cache_read_input_tokens",
        ),
        entry.ref,
        col,
        "cached input token count",
    )
    cost_key, cost_raw = _first_attr(attrs, "gen_ai.usage.cost_microusd")
    cost: int | None = None
    if cost_key is not None and cost_raw is not None:
        cost, error = parse_metric(cost_raw)
        if error is not None:
            col.problem(
                "invalid_cost", f"{cost_key} {error or 'is invalid'}; treated as unknown", entry.ref.with_path(cost_key)
            )
            cost = None
    usage_id = f"usage-{entry.span_id}" if entry.span_id is not None else "usage-" + sha256_text(entry.signature)[:16]
    children = sorted(children_by_parent.get(entry.span_key, []))
    col.usages.append(
        RawUsage(
            usage_id=usage_id,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_tokens,
            cost_microusd=cost,
            chose=tuple(chosen_ids),
            child_call_keys=tuple(children),
            at_ms=entry.start_ms,
            ref=entry.ref,
        )
    )


def _process_agent_delegation(entry: _SpanEntry, context: Any, col: Collector) -> None:
    attrs = entry.attrs
    name_key, raw_name = _first_attr(attrs, "gen_ai.agent.name", "gen_ai.agent.id")
    del name_key
    agent_name = _nonempty_str(raw_name)
    if agent_name is None:
        span_name = _nonempty_str(entry.span.get("name"))
        if span_name is not None:
            agent_name = span_name
            col.problem(
                "missing_agent_name",
                "agent span has no gen_ai.agent.name; used the span name",
                entry.ref,
            )
    if agent_name is not None and contains_clipped_marker(agent_name):
        col.problem("clipped_value", "agent name contains a clipping marker", entry.ref)
    child_run_id_key, child_run_id_raw = _first_attr(attrs, "plotarmor.child_run_id")
    child_run_id = _nonempty_str(child_run_id_raw)
    if child_run_id is None:
        id_source = entry.span_id or sha256_text(entry.signature)[:16]
        child_run_id = f"{context.run.run_id}:agent:{id_source}"
    parent_key = entry.parent_key if entry.parent_kind == "tool" else None
    col.delegations.append(
        RawDelegation(
            child_run_id=child_run_id,
            child_agent=agent_name,
            call_id=None,
            parent_call_key=parent_key,
            at_ms=entry.start_ms,
            ref=entry.ref,
        )
    )
