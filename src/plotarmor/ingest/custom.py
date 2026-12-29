"""Import a JSON document with a small user mapping from source paths to PlotArmor fields."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

from plotarmor.contract import ContractError, loads
from plotarmor.schema import ResultStatus, Role

from .model import (
    Collector,
    RawCall,
    RawDelegation,
    RawEffects,
    RawMessage,
    RawRequests,
    RawResult,
    RawUsage,
    contains_clipped_marker,
    content_signature,
    is_simulated_record,
    maybe_embedded_json,
    normalize_tool_name,
    parse_effect,
    parse_int,
    parse_metric,
    parse_request,
    parse_timestamp_ms,
    record_trace_ids,
)
from .source import JsonDepthError, SourceText, json_spans, raw_ref, sha256_text
from .types import Capability, ImportContext, Place, Ref

CUSTOM_TARGETS = frozenset(
    {
        "kind",
        "trace_id",
        "timestamp",
        "tool",
        "tool_version",
        "call_id",
        "arguments",
        "result",
        "status",
        "error_code",
        "error_message",
        "duration_ms",
        "idempotency_key",
        "model_call_id",
        "retry_of",
        "clipped",
        "simulated",
        "replayed",
        "model",
        "usage_id",
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "cost_microusd",
        "chose",
        "message",
        "message_id",
        "role",
        "final",
        "child_run_id",
        "child_agent",
        "requests",
        "tools",
        "effects",
    }
)
_PATH = re.compile(r"[A-Za-z0-9_-]+(?:\[\d+\])?(?:\.[A-Za-z0-9_-]+(?:\[\d+\])?)*")
_TOKEN = re.compile(r"([A-Za-z0-9_-]+)(?:\[(\d+)\])?")
_MISSING = object()
_ROLE_MAP = {
    "user": Role.USER,
    "human": Role.USER,
    "system": Role.SYSTEM,
    "developer": Role.SYSTEM,
    "assistant": Role.AGENT,
    "agent": Role.AGENT,
    "model": Role.AGENT,
}
_STATUS_MAP = {
    "ok": ResultStatus.OK,
    "success": ResultStatus.OK,
    "succeeded": ResultStatus.OK,
    "error": ResultStatus.ERROR,
    "failed": ResultStatus.ERROR,
    "failure": ResultStatus.ERROR,
    "timeout": ResultStatus.TIMEOUT,
    "timed_out": ResultStatus.TIMEOUT,
    "cancelled": ResultStatus.CANCELLED,
    "canceled": ResultStatus.CANCELLED,
    "refused": ResultStatus.REFUSED,
}


def validate_mapping(mapping: Mapping[str, str] | None) -> dict[str, str]:
    """Check a path-to-field mapping before any record is read. Return target -> path."""
    if mapping is None:
        raise ValueError("a custom mapping is required for this format")
    if not isinstance(mapping, Mapping):
        raise ValueError("mapping must be a mapping of source paths to field names")
    if not mapping:
        raise ValueError("mapping must not be empty")
    by_target: dict[str, str] = {}
    for raw_path, raw_target in mapping.items():
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("every mapping path must be non-empty text")
        if not isinstance(raw_target, str):
            raise ValueError(f"mapping for {raw_path!r} must name a field with text")
        target = raw_target.strip()
        if target not in CUSTOM_TARGETS:
            raise ValueError(f"unknown target field {target!r}")
        path = raw_path.strip()
        if path.startswith("$."):
            path = path[2:]
        if path == "$" or not _PATH.fullmatch(path):
            raise ValueError(f"mapping path {raw_path!r} is not a dotted field path with optional list indexes")
        if target in by_target:
            raise ValueError(f"target field {target!r} is mapped more than once")
        by_target[target] = path
    if "kind" not in by_target:
        raise ValueError("mapping must map a path to the kind field")
    return by_target


def _lookup(record: Any, path: str) -> Any:
    current = record
    for match in _TOKEN.finditer(path):
        name, index = match.group(1), match.group(2)
        if not isinstance(current, dict) or name not in current:
            return _MISSING
        current = current[name]
        if index is not None:
            if not isinstance(current, list):
                return _MISSING
            position = int(index)
            if position >= len(current):
                return _MISSING
            current = current[position]
    return current


def _field_ref(ref: Ref, paths: dict[str, str], target: str) -> Ref:
    return ref.with_path(paths.get(target, target))


def _nonempty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _simulated(record: dict[str, Any], get: Any) -> bool:
    if is_simulated_record(record):
        return True
    for target in ("simulated", "replayed"):
        value = get(target)
        if value is _MISSING:
            continue
        if value is True:
            return True
        if isinstance(value, str) and value.strip().lower() in {
            "true",
            "yes",
            "1",
            "simulated",
            "replayed",
            "replay",
        }:
            return True
    return False


def _duration_ms(value: Any) -> int | None:
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 or value > 2**53 - 1:
            return None
        return int(math.floor(value))
    number, error = parse_int(value, minimum=0)
    if error or number is None:
        return None
    return number


def _supported_capabilities(targets: set[str]) -> set[Capability]:
    supported: set[Capability] = set()
    if {"tool", "arguments"} <= targets:
        supported.add(Capability.TOOL_CALLS)
    if targets & {"result", "status", "error_code", "error_message"}:
        supported.add(Capability.RESULTS)
    if targets & {"error_code", "error_message", "status"}:
        supported.add(Capability.ERRORS)
    if "duration_ms" in targets:
        supported.add(Capability.TIMINGS)
    if "idempotency_key" in targets:
        supported.add(Capability.IDEMPOTENCY_KEYS)
    if targets & {"input_tokens", "output_tokens", "cached_input_tokens"}:
        supported.add(Capability.TOKENS)
    if "message" in targets:
        supported.add(Capability.FINAL_MESSAGE)
    if "requests" in targets:
        supported.add(Capability.REQUESTS)
    if {"tools", "effects"} <= targets:
        supported.add(Capability.EFFECTS)
    return supported


def read_custom(source: SourceText, context: ImportContext, paths: dict[str, str]) -> Collector:
    col = Collector(source.source_name, source.ref)
    col.supported = _supported_capabilities(set(paths))
    try:
        document = loads(source.text)
    except ContractError as exc:
        cause = exc.__cause__
        if isinstance(cause, RecursionError):
            col.problem("too_deep", "custom JSON exceeds the decoder depth limit; not imported", source.ref)
            return col
        place = Place(1, 1, "$")
        if isinstance(cause, json.JSONDecodeError):
            place = Place(cause.lineno, cause.colno, "$")
        col.problem(
            "malformed_json",
            f"custom JSON is not valid JSON: {exc.message.removeprefix('not valid JSON: ')}",
            Ref(source.source_name, place, source.whole_hash),
        )
        return col
    try:
        spans = json_spans(source.text)
    except JsonDepthError as exc:
        spans = {}
        col.problem("too_deep", f"{exc}; source references use the whole source", source.ref)
    if not isinstance(document, (list, dict)):
        col.problem("malformed_custom", "custom JSON must be an object or an array of objects", source.ref)
        return col

    records: list[tuple[str | None, Ref, dict[str, Any]]] = []
    for index, item in enumerate(document if isinstance(document, list) else [document]):
        path = f"$[{index}]" if isinstance(document, list) else "$"
        ref = raw_ref(source.text, spans, path, source)
        if not isinstance(item, dict):
            col.problem("malformed_record", "custom record must be a JSON object", ref)
            continue
        traces = record_trace_ids(item)
        if "trace_id" in paths:
            mapped = _nonempty_str(_lookup(item, paths["trace_id"]))
            if mapped is not None:
                traces.add(mapped)
        if len(traces) > 1:
            col.problem("conflicting_trace_id", "custom record has conflicting trace ids; not imported", ref)
            continue
        records.append((next(iter(traces), None), ref, item))

    timeline: list[tuple[int, str]] = []
    for ref, record in col.select_trace(records, context.trace_id):
        record_path = ref.position.path

        def get(target: str) -> Any:
            path = paths.get(target)
            if path is None:
                return _MISSING
            return _lookup(record, path)

        kind_raw = get("kind")
        if not isinstance(kind_raw, str) or not kind_raw.strip():
            col.problem("missing_kind", f"record at {record_path} has no kind text; not imported", ref)
            continue
        kind = kind_raw.strip().lower()
        clipped_raw = get("clipped")
        record_clipped = clipped_raw is True
        if record_clipped:
            col.problem("clipped_value", "record is marked clipped; values may be incomplete", ref)
        at_ms: int | None = None
        timestamp_raw = get("timestamp")
        if timestamp_raw is not _MISSING:
            milliseconds, error = parse_timestamp_ms(timestamp_raw)
            if error or milliseconds is None:
                col.problem(
                    "invalid_timestamp",
                    f"timestamp {error or 'is invalid'}; at_ms is null",
                    _field_ref(ref, paths, "timestamp"),
                )
                at_ms = None
            else:
                at_ms = milliseconds
                if timeline:
                    previous_ms, previous_path = timeline[-1]
                    if milliseconds < previous_ms:
                        col.problem(
                            "clock_backwards",
                            f"timestamp {milliseconds} at {record_path} is before {previous_path} timestamp {previous_ms}",
                            ref,
                        )
                timeline.append((milliseconds, record_path))

        if kind == "tool_call":
            call_id_raw = get("call_id")
            call_id = _nonempty_str(call_id_raw) if isinstance(call_id_raw, str) else None
            if _simulated(record, get):
                col.simulated(f"id:{call_id}" if call_id else None, ref)
                continue
            tool_raw = get("tool")
            tool = None if tool_raw is _MISSING else tool_raw
            if isinstance(tool, str) and contains_clipped_marker(tool):
                col.problem("clipped_value", "tool name contains a clipping marker", _field_ref(ref, paths, "tool"))
            arguments_raw = get("arguments")
            arguments_present = arguments_raw is not _MISSING
            arguments: Any = None
            arguments_clipped = record_clipped
            if arguments_present:
                arguments = maybe_embedded_json(
                    arguments_raw, paths.get("arguments", "arguments"), ref, col
                )
                if contains_clipped_marker(arguments_raw) or contains_clipped_marker(arguments):
                    arguments_clipped = True
                    col.problem(
                        "clipped_value",
                        "tool arguments contain a clipping marker",
                        _field_ref(ref, paths, "arguments"),
                    )
            tool_version = _nonempty_str(get("tool_version")) if get("tool_version") is not _MISSING else None
            idem_raw = get("idempotency_key")
            idempotency = None
            if idem_raw is not _MISSING and idem_raw is not None:
                if isinstance(idem_raw, str) and idem_raw.strip():
                    idempotency = idem_raw
                    if contains_clipped_marker(idem_raw):
                        col.problem(
                            "clipped_value",
                            "idempotency key contains a clipping marker",
                            _field_ref(ref, paths, "idempotency_key"),
                        )
                else:
                    col.problem(
                        "invalid_idempotency_key",
                        "idempotency_key must be non-empty text",
                        _field_ref(ref, paths, "idempotency_key"),
                    )
            model_call_id = (
                _nonempty_str(get("model_call_id")) if get("model_call_id") is not _MISSING else None
            )
            retry_of = _nonempty_str(get("retry_of")) if get("retry_of") is not _MISSING else None
            key = (
                f"id:{call_id}"
                if call_id is not None
                else "anon:" + sha256_text(content_signature(record))[:16]
            )
            col.calls.append(
                RawCall(
                    key=key,
                    call_id=call_id,
                    tool=tool,
                    tool_version=tool_version,
                    arguments=arguments,
                    arguments_present=arguments_present,
                    arguments_clipped=arguments_clipped,
                    idempotency_key=idempotency,
                    model_call_id=model_call_id,
                    retry_of=retry_of,
                    at_ms=at_ms,
                    ref=ref,
                )
            )
            continue

        if kind == "tool_result":
            call_id_raw = get("call_id")
            call_id = _nonempty_str(call_id_raw) if isinstance(call_id_raw, str) else None
            if _simulated(record, get):
                col.simulated(f"id:{call_id}" if call_id else None, ref)
                continue
            if call_id is None:
                col.problem(
                    "missing_tool_call_id",
                    "tool result has no valid call_id; not imported",
                    _field_ref(ref, paths, "call_id"),
                )
                continue
            status_raw = get("status")
            result_raw = get("result")
            error_code_raw = get("error_code")
            error_message_raw = get("error_message")
            status: ResultStatus | None = None
            if status_raw is not _MISSING:
                if isinstance(status_raw, str) and status_raw.strip().lower() in _STATUS_MAP:
                    status = _STATUS_MAP[status_raw.strip().lower()]
                else:
                    col.problem(
                        "invalid_status",
                        f"status {status_raw!r} is not a tool result status; result not imported",
                        _field_ref(ref, paths, "status"),
                    )
                    continue
            elif error_code_raw is not _MISSING or error_message_raw is not _MISSING:
                status = ResultStatus.ERROR
            elif result_raw is not _MISSING:
                status = ResultStatus.OK
            else:
                col.problem("missing_status", "tool result has no status, result or error; not imported", ref)
                continue
            result_present = result_raw is not _MISSING
            result_value: Any = None
            result_clipped = record_clipped
            if result_present:
                result_value = maybe_embedded_json(result_raw, paths.get("result", "result"), ref, col)
                if contains_clipped_marker(result_raw) or contains_clipped_marker(result_value):
                    result_clipped = True
                    col.problem(
                        "clipped_value",
                        "tool result contains a clipping marker",
                        _field_ref(ref, paths, "result"),
                    )
            error_code: Any = None
            error_message: Any = None
            if error_code_raw is not _MISSING and error_code_raw is not None:
                if isinstance(error_code_raw, str):
                    error_code = error_code_raw
                else:
                    col.problem("invalid_error", "error_code must be text", _field_ref(ref, paths, "error_code"))
            if error_message_raw is not _MISSING and error_message_raw is not None:
                if isinstance(error_message_raw, str):
                    error_message = error_message_raw
                else:
                    col.problem(
                        "invalid_error",
                        "error_message must be text",
                        _field_ref(ref, paths, "error_message"),
                    )
            if contains_clipped_marker(error_code) or contains_clipped_marker(error_message):
                col.problem("clipped_value", "error text contains a clipping marker", ref)
            duration_raw = get("duration_ms")
            duration = None if duration_raw is _MISSING else _duration_ms(duration_raw)
            col.results.append(
                RawResult(
                    call_key=f"id:{call_id}",
                    call_id=call_id,
                    status=status,
                    result=result_value if status is ResultStatus.OK else None,
                    result_present=result_present,
                    result_clipped=result_clipped,
                    error_code=error_code,
                    error_message=error_message,
                    duration_ms=duration,
                    at_ms=at_ms,
                    ref=ref,
                )
            )
            continue

        if kind in ("message", "final_message"):
            content_raw = get("message")
            if content_raw is _MISSING:
                col.problem("missing_message_content", "message has no content; not imported", ref)
                continue
            content = maybe_embedded_json(content_raw, paths.get("message", "message"), ref, col)
            content_clipped = record_clipped
            if contains_clipped_marker(content_raw) or contains_clipped_marker(content):
                content_clipped = True
                col.problem(
                    "clipped_value",
                    "message content contains a clipping marker",
                    _field_ref(ref, paths, "message"),
                )
            if kind == "final_message":
                role = Role.AGENT
                final = True
            else:
                role_raw = get("role")
                parsed_role = (
                    _ROLE_MAP.get(role_raw.strip().lower()) if isinstance(role_raw, str) else None
                )
                if parsed_role is None:
                    col.problem("invalid_role", f"message role {role_raw!r} is not supported; not imported", ref)
                    continue
                role = parsed_role
                final = False
                final_raw = get("final")
                if final_raw is not _MISSING:
                    if isinstance(final_raw, bool):
                        final = final_raw
                    else:
                        col.problem("invalid_final", "final must be true or false; stored as false", ref)
            message_id = (
                _nonempty_str(get("message_id")) if get("message_id") is not _MISSING else None
            )
            col.messages.append(
                RawMessage(
                    message_id=message_id,
                    role=role.value,
                    content=content,
                    content_present=True,
                    content_clipped=content_clipped,
                    final=final,
                    at_ms=at_ms,
                    ref=ref,
                )
            )
            continue

        if kind == "model_usage":
            model_raw = get("model")
            model = _nonempty_str(model_raw) if isinstance(model_raw, str) else None
            tokens: dict[str, int | None] = {"input": None, "output": None, "cached": None}
            for slot, target in (
                ("input", "input_tokens"),
                ("output", "output_tokens"),
                ("cached", "cached_input_tokens"),
            ):
                token_raw = get(target)
                if token_raw is _MISSING or token_raw is None:
                    continue
                number, error = parse_metric(token_raw)
                if error is not None:
                    col.problem(
                        "invalid_token_count",
                        f"{target} {error or 'is invalid'}; treated as unknown",
                        _field_ref(ref, paths, target),
                    )
                elif number is not None:
                    tokens[slot] = number
            cost_raw = get("cost_microusd")
            cost: int | None = None
            if cost_raw is not _MISSING and cost_raw is not None:
                cost, error = parse_metric(cost_raw)
                if error is not None:
                    col.problem(
                        "invalid_cost",
                        f"cost_microusd {error or 'is invalid'}; treated as unknown",
                        _field_ref(ref, paths, "cost_microusd"),
                    )
                    cost = None
            chose_raw = get("chose")
            chose: tuple[str, ...] = ()
            if chose_raw is not _MISSING:
                parsed_chose = maybe_embedded_json(chose_raw, paths.get("chose", "chose"), ref, col)
                if isinstance(parsed_chose, list) and all(
                    isinstance(item, str) and item.strip() for item in parsed_chose
                ):
                    chose = tuple(item for item in parsed_chose if isinstance(item, str))
                else:
                    col.problem("invalid_chose", "chose must be a list of tool call ids", _field_ref(ref, paths, "chose"))
            usage_id = _nonempty_str(get("usage_id")) if get("usage_id") is not _MISSING else None
            col.usages.append(
                RawUsage(
                    usage_id=usage_id,
                    model=model,
                    input_tokens=tokens["input"],
                    output_tokens=tokens["output"],
                    cached_input_tokens=tokens["cached"],
                    cost_microusd=cost,
                    chose=chose,
                    at_ms=at_ms,
                    ref=ref,
                )
            )
            continue

        if kind == "delegation":
            agent_raw = get("child_agent")
            child_agent = _nonempty_str(agent_raw) if isinstance(agent_raw, str) else None
            if isinstance(child_agent, str) and contains_clipped_marker(child_agent):
                col.problem(
                    "clipped_value",
                    "agent name contains a clipping marker",
                    _field_ref(ref, paths, "child_agent"),
                )
            child_run_id = (
                _nonempty_str(get("child_run_id")) if get("child_run_id") is not _MISSING else None
            )
            call_id = _nonempty_str(get("call_id")) if get("call_id") is not _MISSING else None
            col.delegations.append(
                RawDelegation(
                    child_run_id=child_run_id,
                    child_agent=child_agent,
                    call_id=call_id,
                    at_ms=at_ms,
                    ref=ref,
                )
            )
            continue

        if kind == "requests":
            requests_raw = get("requests")
            if requests_raw is _MISSING:
                col.problem("invalid_requests", "requests record has no requests field", ref)
                continue
            parsed_requests = maybe_embedded_json(requests_raw, paths.get("requests", "requests"), ref, col)
            if not isinstance(parsed_requests, list):
                col.problem("invalid_requests", "requests must be a list", _field_ref(ref, paths, "requests"))
                continue
            requests = []
            for index, item in enumerate(parsed_requests):
                try:
                    requests.append(parse_request(item))
                except ValueError as exc:
                    col.problem(
                        "invalid_request",
                        f"request {index} is invalid: {exc}",
                        _field_ref(ref, paths, "requests").with_path(f"[{index}]"),
                    )
            if requests:
                col.requests_seen = True
                col.requests.append(RawRequests(tuple(requests), ref))
            elif not parsed_requests:
                col.requests_seen = True
                col.requests.append(RawRequests((), ref))
            else:
                col.problem(
                    "invalid_requests",
                    "requests record has no valid items; requests stay unknown",
                    ref,
                )
            continue

        if kind == "effects_read":
            tools_raw = get("tools")
            effects_raw = get("effects")
            parsed_tools = (
                _MISSING
                if tools_raw is _MISSING
                else maybe_embedded_json(tools_raw, paths.get("tools", "tools"), ref, col)
            )
            parsed_effects = (
                _MISSING
                if effects_raw is _MISSING
                else maybe_embedded_json(effects_raw, paths.get("effects", "effects"), ref, col)
            )
            tools: list[str] = []
            valid_lists = True
            if isinstance(parsed_tools, list):
                for index, item in enumerate(parsed_tools):
                    safe, changed = normalize_tool_name(item)
                    if safe is None:
                        col.problem(
                            "invalid_tool_name",
                            f"tool {index} has no valid name",
                            _field_ref(ref, paths, "tools").with_path(f"[{index}]"),
                        )
                        continue
                    if changed:
                        col.problem(
                            "tool_name_normalized",
                            f"tool name {item!r} is stored as {safe!r}",
                            _field_ref(ref, paths, "tools").with_path(f"[{index}]"),
                        )
                    tools.append(safe)
            else:
                valid_lists = False
                col.problem("missing_effects", "effects record needs a tools list", _field_ref(ref, paths, "tools"))
            effects = []
            if isinstance(parsed_effects, list):
                for index, item in enumerate(parsed_effects):
                    try:
                        effect = parse_effect(item)
                    except ValueError as exc:
                        col.problem(
                            "invalid_effect",
                            f"effect {index} is invalid: {exc}",
                            _field_ref(ref, paths, "effects").with_path(f"[{index}]"),
                        )
                        continue
                    safe, changed = normalize_tool_name(effect.tool)
                    if safe is None:
                        col.problem(
                            "invalid_tool_name",
                            f"effect {index} has no valid tool name",
                            _field_ref(ref, paths, "effects").with_path(f"[{index}]"),
                        )
                        continue
                    if changed:
                        col.problem(
                            "tool_name_normalized",
                            f"tool name {effect.tool!r} is stored as {safe!r}",
                            _field_ref(ref, paths, "effects").with_path(f"[{index}]"),
                        )
                        effect = type(effect)(effect.id, safe, effect.call_id, effect.idempotency_key, effect.fields)
                    if safe not in tools:
                        col.problem(
                            "effect_tool_not_listed",
                            f"effect tool {safe!r} is not in tools; not imported",
                            _field_ref(ref, paths, "effects").with_path(f"[{index}]"),
                        )
                        continue
                    effects.append(effect)
            else:
                valid_lists = False
                col.problem("missing_effects", "effects record needs an effects list", _field_ref(ref, paths, "effects"))
            if valid_lists and (effects or (parsed_effects == [] and not record_clipped)):
                col.effects.append(RawEffects(tuple(tools), tuple(effects), at_ms, ref))
            continue

        col.problem("unknown_kind", f"record kind {kind!r} is not supported; not imported", ref)

    if col.simulated_keys:
        col.calls = [call for call in col.calls if call.key not in col.simulated_keys]
        col.results = [result for result in col.results if result.call_key not in col.simulated_keys]
    return col
