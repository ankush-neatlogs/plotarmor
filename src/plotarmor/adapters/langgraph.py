"""Wrap LangGraph and LangChain tools so PlotArmor records and protects them."""

from __future__ import annotations

import functools
from collections.abc import Mapping
from typing import Any, cast

from plotarmor.adapters._common import declarations, missing_extra, take, unknown_declarations
from plotarmor.runtime import Armor, Run, current_run
from plotarmor.runtime.payloads import must_be_there


def _load() -> tuple[Any, Any]:
    try:
        from langchain_core.runnables.config import ensure_config
        from langchain_core.tools import BaseTool
    except ImportError as exc:
        raise missing_extra("langgraph") from exc
    return BaseTool, ensure_config


def wrap(
    armor: Armor,
    tools: Any,
    declare: Mapping[str, Any] | None = None,
) -> Any:
    """Wrap LangChain `BaseTool` objects or plain functions, and return the same shape.

    Wrap plain functions before the framework turns them into tools. A tool object keeps its
    name, description and schema. `declare` maps a tool name to what `armor.tool()` takes.
    """
    base_tool, ensure_config = _load()
    pending = declarations(declare)
    if isinstance(tools, Mapping):
        wrapped: dict[Any, Any] = {}
        for key, item in tools.items():
            if isinstance(item, base_tool):
                wrapped[key] = _wrap_tool(armor, item, take(pending, item.name), ensure_config)
            else:
                settings = take(pending, key)
                wrapped[key] = armor.wrap({str(key): item}, declare={str(key): cast(Any, settings)})[key]
        unknown_declarations(pending)
        return wrapped
    if isinstance(tools, (list, tuple)):
        items = []
        for item in tools:
            if isinstance(item, base_tool):
                items.append(_wrap_tool(armor, item, take(pending, item.name), ensure_config))
            else:
                name = getattr(item, "__name__", "")
                items.append(armor.tool(item, **take(pending, name)))
        unknown_declarations(pending)
        return type(tools)(items)
    if isinstance(tools, base_tool):
        result = _wrap_tool(armor, tools, take(pending, tools.name), ensure_config)
    else:
        result = armor.tool(tools, **take(pending, getattr(tools, "__name__", "")))
    unknown_declarations(pending)
    return result


def _wrap_tool(armor: Armor, tool: Any, settings: dict[str, Any], ensure_config: Any) -> Any:
    func = getattr(tool, "func", None)
    coro = getattr(tool, "coroutine", None)
    if func is None and coro is None:
        raise TypeError(
            f"{tool.name!r} is a {type(tool).__name__} without a Python function. "
            "Wrap the function before the framework makes the tool"
        )
    settings = {"name": tool.name, **settings}
    updates: dict[str, Any] = {}
    if func is not None:
        updates["func"] = _with_call_id(armor.tool(func, **settings), False, ensure_config)
    if coro is not None:
        updates["coroutine"] = _with_call_id(armor.tool(coro, **settings), True, ensure_config)
    return tool.model_copy(update=updates)


def _with_call_id(function: Any, is_async: bool, ensure_config: Any) -> Any:
    if is_async:

        @functools.wraps(function)
        async def async_call(*args: Any, **kwargs: Any) -> Any:
            call_id = _tool_call_id(ensure_config)
            run = current_run()
            if run is not None and call_id is not None:
                with run.calling(call_id):
                    return await function(*args, **kwargs)
            return await function(*args, **kwargs)

        return async_call

    @functools.wraps(function)
    def call(*args: Any, **kwargs: Any) -> Any:
        call_id = _tool_call_id(ensure_config)
        run = current_run()
        if run is not None and call_id is not None:
            with run.calling(call_id):
                return function(*args, **kwargs)
        return function(*args, **kwargs)

    return call


def _tool_call_id(ensure_config: Any) -> str | None:
    try:
        config = ensure_config()
    except Exception:  # noqa: BLE001 - the tool must run even when no config is available
        return None
    metadata = config.get("metadata") if isinstance(config, Mapping) else None
    value = metadata.get("lc_tool_call_id") if isinstance(metadata, Mapping) else None
    return value if isinstance(value, str) and value else None


def record(run: Run, result: Any, *, model: str | None = None) -> None:
    """Record the token usage of each model message and the final message of a LangGraph result.

    `result` is the state returned by the graph, with `messages`, or a list of messages. `model`
    names the model when the messages do not carry its name.
    """
    must_be_there(result, "record(run, ...)")
    messages = _messages(result)
    for message in messages:
        if _kind(message) in ("ai", "assistant"):
            _record_usage(run, message, model)
    for message in reversed(messages):
        if _kind(message) in ("ai", "assistant"):
            text = _text(message)
            if text:
                run.final(text)
            return


def _messages(result: Any) -> list[Any]:
    if isinstance(result, Mapping):
        found = result.get("messages")
        return list(found) if isinstance(found, (list, tuple)) else []
    if isinstance(result, (list, tuple)):
        return list(result)
    return [result] if hasattr(result, "content") else []


def _kind(message: Any) -> str:
    kind = getattr(message, "type", None) or getattr(message, "role", None)
    return str(getattr(kind, "value", kind) or "")


def _text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for block in content:
            value = block.get("text") if isinstance(block, Mapping) else getattr(block, "text", None)
            if isinstance(value, str) and value:
                parts.append(value)
        return "\n".join(parts)
    return str(content) if content else ""


def _record_usage(run: Run, message: Any, model: str | None) -> None:
    metadata = getattr(message, "response_metadata", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    name = model or metadata.get("model_name") or metadata.get("model") or "unknown"
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, Mapping) and usage:
        details = usage.get("input_token_details")
        cached = details.get("cache_read") if isinstance(details, Mapping) else None
        input_tokens = _number(usage.get("input_tokens"))
        output_tokens = _number(usage.get("output_tokens"))
        cached_input = _number(cached)
        if input_tokens is not None or output_tokens is not None or cached_input is not None:
            run.usage(
                str(name),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=cached_input,
            )
        return
    tokens = metadata.get("token_usage") or metadata.get("usage")
    if isinstance(tokens, Mapping) and tokens:
        input_tokens = _number(tokens.get("prompt_tokens", tokens.get("input_tokens")))
        output_tokens = _number(tokens.get("completion_tokens", tokens.get("output_tokens")))
        if input_tokens is not None or output_tokens is not None:
            run.usage(str(name), input_tokens=input_tokens, output_tokens=output_tokens)


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
