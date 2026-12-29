"""Import structured logs written as JSON Lines."""

from __future__ import annotations

import json
import math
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
from .source import SourceLine, SourceText, sha256_text
from .types import ALL_CAPABILITIES, ImportContext, Place, Ref

_KIND_KEYS = ("kind", "type", "event", "event_type")
_TOOL_CALL_KINDS = {"tool_call", "tool_call_started", "tool_start"}
_TOOL_RESULT_KINDS = {"tool_result", "tool_call_finished", "tool_end"}
_MESSAGE_KINDS = {"message"}
_MODEL_KINDS = {"model_usage"}
_DELEGATION_KINDS = {"delegation"}
_REQUESTS_KINDS = {"requests"}
_EFFECTS_KINDS = {"effects_read", "effects"}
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


def _get(record: dict[str, Any], *names: str) -> tuple[str | None, Any]:
    for name in names:
        if name in record:
            return name, record[name]
    return None, None


def _nonempty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _kind_text(record: dict[str, Any]) -> tuple[str | None, str | None]:
    for key in _KIND_KEYS:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return key, value.strip().lower()
    return None, None


def _recognized_kind(kind: str | None) -> bool:
    return kind in (
        _TOOL_CALL_KINDS
        | _TOOL_RESULT_KINDS
        | _MESSAGE_KINDS
        | _MODEL_KINDS
        | _DELEGATION_KINDS
        | _REQUESTS_KINDS
        | _EFFECTS_KINDS
        | {"final_message"}
    )


def _record_ref(line: SourceLine, source_name: str) -> Ref:
    stripped = len(line.text) - len(line.text.lstrip())
    return Ref(
        source_name,
        Place(line.number, stripped + 1, f"line[{line.number}]"),
        line.sha256,
    )


def _timestamp(
    record: dict[str, Any],
    ref: Ref,
    col: Collector,
    timeline: list[tuple[int, int]],
) -> int | None:
    key, raw = _get(record, "timestamp", "time", "ts", "at_ms")
    if key is None:
        return None
    milliseconds, error = parse_timestamp_ms(raw)
    if error or milliseconds is None:
        col.problem(
            "invalid_timestamp",
            f"{key} {error or 'is invalid'}; at_ms is null",
            ref.with_path(key),
        )
        return None
    if timeline:
        previous_ms, previous_line = timeline[-1]
        if milliseconds < previous_ms:
            col.problem(
                "clock_backwards",
                f"timestamp {milliseconds} is before line {previous_line} timestamp {previous_ms}",
                ref,
            )
    assert ref.position.line is not None
    timeline.append((milliseconds, ref.position.line))
    return milliseconds


def _duration_ms(value: Any) -> int | None:
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            return None
        if value > 2**53 - 1:
            return None
        return int(math.floor(value))
    number, error = parse_int(value, minimum=0)
    if error or number is None:
        return None
    return number


def _field_str(record: dict[str, Any], *names: str) -> tuple[str | None, str | None]:
    key, value = _get(record, *names)
    return key, value if isinstance(value, str) and value.strip() else None


def _parse_clipped_flag(record: dict[str, Any], ref: Ref, col: Collector) -> bool:
    for key in ("clipped", "truncated"):
        if record.get(key) is True:
            col.problem("clipped_value", f"record is marked {key}; values may be incomplete", ref)
            return True
    return False


def read_logs(source: SourceText, context: ImportContext) -> Collector:
    col = Collector(source.source_name, source.ref)
    col.supported = set(ALL_CAPABILITIES)
    records: list[tuple[str | None, Ref, dict[str, Any]]] = []

    for line in source.lines:
        if not line.text.strip():
            continue
        ref = _record_ref(line, source.source_name)
        try:
            parsed = loads(line.text)
        except ContractError as exc:
            cause = exc.__cause__
            if isinstance(cause, RecursionError):
                col.problem("too_deep", "JSON line exceeds the decoder depth limit; not imported", ref)
                continue
            column = cause.colno if isinstance(cause, json.JSONDecodeError) else ref.position.column
            ref = Ref(
                source.source_name,
                Place(line.number, column, f"line[{line.number}]"),
                line.sha256,
            )
            col.problem("malformed_line", f"line is not valid JSON: {exc.message.removeprefix('not valid JSON: ')}", ref)
            continue
        if not isinstance(parsed, dict):
            col.problem("malformed_line", "JSON line is not an object", ref)
            continue
        record = parsed

        skip_line = False
        if not _recognized_kind(_kind_text(record)[1]):
            for candidate in ("message", "msg", "body", "event"):
                value = record.get(candidate)
                if not isinstance(value, str) or not value.strip().startswith("{"):
                    continue
                try:
                    embedded = loads(value)
                except ContractError as exc:
                    col.problem(
                        "invalid_embedded_json",
                        f"embedded JSON in {candidate} is not valid JSON: {exc.message.removeprefix('not valid JSON: ')}",
                        ref.with_path(candidate),
                    )
                    skip_line = True
                    break
                if isinstance(embedded, dict) and _recognized_kind(
                    str(embedded.get("kind", embedded.get("type", embedded.get("event", embedded.get("event_type", ""))))).strip().lower()
                ):
                    merged = dict(parsed)
                    merged.pop(candidate, None)
                    merged.update(embedded)
                    record = merged
                    break
        if skip_line:
            continue
        traces = record_trace_ids(record) | record_trace_ids(parsed)
        if len(traces) > 1:
            col.problem("conflicting_trace_id", "log record has conflicting trace ids; not imported", ref)
            continue
        records.append((next(iter(traces), None), ref, record))

    timeline: list[tuple[int, int]] = []
    for ref, record in col.select_trace(records, context.trace_id):
        kind_key, kind = _kind_text(record)
        if kind is None:
            col.problem("missing_kind", "log record has no kind or type field; not imported", ref)
            continue
        record_clipped = _parse_clipped_flag(record, ref, col)
        at_ms = _timestamp(record, ref, col, timeline)

        if kind in _TOOL_CALL_KINDS:
            call_id_key, call_id_raw = _get(record, "call_id", "tool_call_id", "toolCallId")
            call_id = _nonempty_str(call_id_raw) if isinstance(call_id_raw, str) else None
            del call_id_key
            if is_simulated_record(record):
                col.simulated(f"id:{call_id}" if call_id else None, ref)
                continue
            args_key, args_raw = _get(record, "arguments", "args", "input")
            arguments_present = args_key is not None
            arguments: Any = None
            arguments_clipped = record_clipped
            if arguments_present:
                arguments = maybe_embedded_json(args_raw, args_key or "arguments", ref, col)
                if contains_clipped_marker(args_raw) or contains_clipped_marker(arguments):
                    arguments_clipped = True
                    col.problem("clipped_value", "tool arguments contain a clipping marker", ref.with_path("arguments"))
            tool_key, tool_raw = _get(record, "tool", "tool_name", "name")
            del tool_key
            if isinstance(tool_raw, str) and contains_clipped_marker(tool_raw):
                col.problem("clipped_value", "tool name contains a clipping marker", ref)
            _, version = _field_str(record, "tool_version", "version")
            idem_key, idem_raw = _get(record, "idempotency_key", "idempotencyKey")
            idempotency = None
            if idem_key is not None and idem_raw is not None:
                if isinstance(idem_raw, str) and idem_raw.strip():
                    idempotency = idem_raw
                    if contains_clipped_marker(idem_raw):
                        col.problem("clipped_value", "idempotency key contains a clipping marker", ref.with_path(idem_key))
                else:
                    col.problem("invalid_idempotency_key", f"{idem_key} must be non-empty text", ref.with_path(idem_key))
            model_key, model_call_id = _field_str(record, "model_call_id", "modelCallId")
            retry_key, retry_of = _field_str(record, "retry_of", "retryOf")
            del model_key, retry_key
            key = f"id:{call_id}" if call_id is not None else "anon:" + sha256_text(content_signature(record))[:16]
            col.calls.append(
                RawCall(
                    key=key,
                    call_id=call_id,
                    tool=tool_raw,
                    tool_version=version,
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

        if kind in _TOOL_RESULT_KINDS:
            call_key_name, call_id_raw = _get(record, "call_id", "tool_call_id", "toolCallId")
            call_id = _nonempty_str(call_id_raw) if isinstance(call_id_raw, str) else None
            if is_simulated_record(record):
                col.simulated(f"id:{call_id}" if call_id else None, ref)
                continue
            if call_id is None:
                col.problem(
                    "missing_tool_call_id",
                    f"tool result has no valid {call_key_name or 'call_id'}; not imported",
                    ref,
                )
                continue
            status_key, status_raw = _get(record, "status")
            result_key, result_raw = _get(record, "result", "output")
            error_key, error_raw = _get(record, "error")
            error_code_key, error_code_raw = _get(record, "error_code", "errorCode", "error_type")
            error_message_key, error_message_raw = _get(record, "error_message", "errorMessage")
            status: ResultStatus | None = None
            if status_key is not None:
                if isinstance(status_raw, str) and status_raw.strip().lower() in _STATUS_MAP:
                    status = _STATUS_MAP[status_raw.strip().lower()]
                else:
                    col.problem("invalid_status", f"status {status_raw!r} is not a tool result status; result not imported", ref.with_path(status_key))
                    continue
            elif error_key is not None or error_code_key is not None or error_message_key is not None:
                status = ResultStatus.ERROR
            elif result_key is not None:
                status = ResultStatus.OK
            else:
                col.problem("missing_status", "tool result has no status, result or error; not imported", ref)
                continue
            result_value: Any = None
            result_present = result_key is not None
            result_clipped = record_clipped
            if result_present:
                result_value = maybe_embedded_json(result_raw, result_key or "result", ref, col)
                if contains_clipped_marker(result_raw) or contains_clipped_marker(result_value):
                    result_clipped = True
                    col.problem("clipped_value", "tool result contains a clipping marker", ref.with_path("result"))
            error_code: Any = None
            error_message: Any = None
            if isinstance(error_raw, dict):
                code_value = error_raw.get("code", error_raw.get("type"))
                message_value = error_raw.get("message")
                if isinstance(code_value, str):
                    error_code = code_value
                if isinstance(message_value, str):
                    error_message = message_value
                if error_code is None and error_message is None:
                    col.problem("invalid_error", "error object needs code or message text", ref.with_path(error_key or "error"))
            elif isinstance(error_raw, str):
                error_message = error_raw
            elif error_raw is not None:
                col.problem("invalid_error", "error must be text or an object", ref.with_path(error_key or "error"))
            if isinstance(error_code_raw, str):
                error_code = error_code_raw
            elif error_code_raw is not None:
                col.problem("invalid_error", "error_code must be text", ref.with_path(error_code_key or "error_code"))
            if isinstance(error_message_raw, str):
                error_message = error_message_raw
            elif error_message_raw is not None:
                col.problem("invalid_error", "error_message must be text", ref.with_path(error_message_key or "error_message"))
            if contains_clipped_marker(error_code) or contains_clipped_marker(error_message):
                col.problem("clipped_value", "error text contains a clipping marker", ref)
            duration_key, duration_raw = _get(record, "duration_ms", "durationMs", "duration")
            del duration_key
            duration = None if duration_raw is None else _duration_ms(duration_raw)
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

        if kind in _MESSAGE_KINDS or kind == "final_message":
            content_key, content_raw = _get(record, "message", "content", "msg", "body", "text")
            if content_key is None:
                col.problem("missing_message_content", "message record has no content; not imported", ref)
                continue
            content = maybe_embedded_json(content_raw, content_key, ref, col)
            content_clipped = record_clipped
            if contains_clipped_marker(content_raw) or contains_clipped_marker(content):
                content_clipped = True
                col.problem("clipped_value", "message content contains a clipping marker", ref.with_path("content"))
            if kind == "final_message":
                role = Role.AGENT
                final = True
            else:
                role_key, role_raw = _get(record, "role")
                parsed_role = (
                    _ROLE_MAP.get(role_raw.strip().lower()) if isinstance(role_raw, str) else None
                )
                if parsed_role is None:
                    col.problem("invalid_role", f"message role {role_raw!r} is not supported; not imported", ref)
                    continue
                role = parsed_role
                final = False
                if "final" in record or "is_final" in record:
                    final_raw = record.get("final", record.get("is_final"))
                    if isinstance(final_raw, bool):
                        final = final_raw
                    else:
                        col.problem("invalid_final", "final must be true or false; stored as false", ref)
            message_key, message_id = _field_str(record, "message_id", "messageId")
            del message_key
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

        if kind in _MODEL_KINDS:
            model_key, model_raw = _get(record, "model", "model_name")
            model = _nonempty_str(model_raw) if isinstance(model_raw, str) else None
            if model_key is not None and model_raw is not None and not isinstance(model_raw, str):
                col.problem("invalid_model", f"{model_key} must be text", ref.with_path(model_key))
            tokens: dict[str, int | None] = {"input": None, "output": None, "cached": None}
            for slot, names in (
                ("input", ("input_tokens", "inputTokens")),
                ("output", ("output_tokens", "outputTokens")),
                ("cached", ("cached_input_tokens", "cachedInputTokens")),
            ):
                token_key, token_raw = _get(record, *names)
                if token_key is None or token_raw is None:
                    continue
                number, error = parse_metric(token_raw)
                if error is not None:
                    col.problem(
                        "invalid_token_count",
                        f"{token_key} {error or 'is invalid'}; treated as unknown",
                        ref.with_path(token_key),
                    )
                elif number is not None:
                    tokens[slot] = number
            cost_key, cost_raw = _get(record, "cost_microusd", "costMicrousd")
            cost: int | None = None
            if cost_key is not None and cost_raw is not None:
                cost, error = parse_metric(cost_raw)
                if error is not None:
                    col.problem("invalid_cost", f"{cost_key} {error or 'is invalid'}; treated as unknown", ref.with_path(cost_key))
                    cost = None
            chose_key, chose_raw = _get(record, "chose", "tool_call_ids", "requested_calls")
            chose: tuple[str, ...] = ()
            if chose_key is not None:
                parsed_chose = maybe_embedded_json(chose_raw, chose_key, ref, col)
                if isinstance(parsed_chose, list) and all(
                    isinstance(item, str) and item.strip() for item in parsed_chose
                ):
                    chose = tuple(item for item in parsed_chose if isinstance(item, str))
                else:
                    col.problem("invalid_chose", f"{chose_key} must be a list of tool call ids", ref.with_path(chose_key))
            usage_key, usage_id = _field_str(record, "usage_id", "usageId")
            del usage_key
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

        if kind in _DELEGATION_KINDS:
            agent_key, agent_raw = _get(record, "child_agent", "agent", "childAgent")
            child_agent = _nonempty_str(agent_raw) if isinstance(agent_raw, str) else None
            del agent_key
            if isinstance(child_agent, str) and contains_clipped_marker(child_agent):
                col.problem("clipped_value", "agent name contains a clipping marker", ref)
            child_key, child_run_id = _field_str(record, "child_run_id", "childRunId")
            call_key, call_id = _field_str(record, "call_id", "tool_call_id")
            del child_key, call_key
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

        if kind in _REQUESTS_KINDS:
            requests_key, requests_raw = _get(record, "requests")
            parsed_requests = maybe_embedded_json(requests_raw, requests_key or "requests", ref, col)
            if not isinstance(parsed_requests, list):
                col.problem("invalid_requests", "requests must be a list", ref.with_path(requests_key or "requests"))
                continue
            requests = []
            for index, item in enumerate(parsed_requests):
                try:
                    requests.append(parse_request(item))
                except ValueError as exc:
                    col.problem(
                        "invalid_request",
                        f"request {index} is invalid: {exc}",
                        ref.with_path(f"{requests_key or 'requests'}[{index}]"),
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

        if kind in _EFFECTS_KINDS:
            tools_key, tools_raw = _get(record, "tools")
            effects_key, effects_raw = _get(record, "effects")
            parsed_tools = maybe_embedded_json(tools_raw, tools_key or "tools", ref, col)
            parsed_effects = maybe_embedded_json(effects_raw, effects_key or "effects", ref, col)
            tools: list[str] = []
            if isinstance(parsed_tools, list):
                for index, item in enumerate(parsed_tools):
                    safe, changed = normalize_tool_name(item)
                    if safe is None:
                        col.problem("invalid_tool_name", f"tool {index} has no valid name", ref.with_path(f"tools[{index}]"))
                        continue
                    if changed:
                        col.problem("tool_name_normalized", f"tool name {item!r} is stored as {safe!r}", ref.with_path(f"tools[{index}]"))
                    tools.append(safe)
            else:
                col.problem("missing_effects", "effects record needs a tools list", ref.with_path(tools_key or "tools"))
            effects = []
            if isinstance(parsed_effects, list):
                for index, item in enumerate(parsed_effects):
                    try:
                        effect = parse_effect(item)
                    except ValueError as exc:
                        col.problem("invalid_effect", f"effect {index} is invalid: {exc}", ref.with_path(f"effects[{index}]"))
                        continue
                    safe, changed = normalize_tool_name(effect.tool)
                    if safe is None:
                        col.problem("invalid_tool_name", f"effect {index} has no valid tool name", ref.with_path(f"effects[{index}]"))
                        continue
                    if changed:
                        col.problem("tool_name_normalized", f"tool name {effect.tool!r} is stored as {safe!r}", ref.with_path(f"effects[{index}]"))
                        effect = type(effect)(effect.id, safe, effect.call_id, effect.idempotency_key, effect.fields)
                    if safe not in tools:
                        col.problem("effect_tool_not_listed", f"effect tool {safe!r} is not in tools; not imported", ref.with_path(f"effects[{index}]"))
                        continue
                    effects.append(effect)
            else:
                col.problem("missing_effects", "effects record needs an effects list", ref.with_path(effects_key or "effects"))
            if effects or (parsed_effects == [] and not record_clipped):
                col.effects.append(RawEffects(tuple(tools), tuple(effects), at_ms, ref))
            continue

        col.problem("unknown_kind", f"log record kind {kind!r} is not supported; not imported", ref)

    if col.simulated_keys:
        col.calls = [call for call in col.calls if call.key not in col.simulated_keys]
        col.results = [result for result in col.results if result.call_key not in col.simulated_keys]
    return col
