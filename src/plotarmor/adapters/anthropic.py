"""Wrap Anthropic SDK function tools and tool loops so PlotArmor records and protects them."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any, cast

from plotarmor.adapters._common import declarations, missing_extra, take, unknown_declarations
from plotarmor.runtime import Armor, Run
from plotarmor.runtime.payloads import must_be_there


def _load() -> tuple[type[Any], type[Any]]:
    try:
        from anthropic.lib.tools import BetaAsyncFunctionTool, BetaFunctionTool
    except ImportError as exc:
        raise missing_extra("anthropic") from exc
    return BetaFunctionTool, BetaAsyncFunctionTool


def wrap(
    armor: Armor,
    tools: Any,
    declare: Mapping[str, Any] | None = None,
) -> Any:
    """Wrap Anthropic `@beta_tool` / `@beta_async_tool` objects or plain functions.

    Returns the same shape. A wrapped tool keeps its name, description, schema and extras.
    `declare` maps a tool name to what `armor.tool()` takes.
    """
    beta_tool, beta_async_tool = _load()
    classes = (beta_tool, beta_async_tool)
    pending = declarations(declare)
    if isinstance(tools, Mapping):
        wrapped: dict[Any, Any] = {}
        for key, item in tools.items():
            if isinstance(item, classes):
                wrapped[key] = _wrap_tool(armor, item, take(pending, item.name))
            else:
                settings = take(pending, key)
                wrapped[key] = armor.wrap({str(key): item}, declare={str(key): cast(Any, settings)})[key]
        unknown_declarations(pending)
        return wrapped
    if isinstance(tools, (list, tuple)):
        items = []
        for item in tools:
            if isinstance(item, classes):
                items.append(_wrap_tool(armor, item, take(pending, item.name)))
            else:
                name = getattr(item, "__name__", "")
                items.append(armor.tool(item, **take(pending, name)))
        unknown_declarations(pending)
        return type(tools)(items)
    if isinstance(tools, classes):
        result = _wrap_tool(armor, tools, take(pending, tools.name))
    else:
        result = armor.tool(tools, **take(pending, getattr(tools, "__name__", "")))
    unknown_declarations(pending)
    return result


def _wrap_tool(armor: Armor, tool: Any, settings: dict[str, Any]) -> Any:
    original = getattr(tool, "func", None)
    if original is None:
        raise TypeError(
            f"{getattr(tool, 'name', tool)!r} has no Python function. "
            "Wrap the function before the framework makes the tool"
        )
    wrapped = armor.tool(original, **{"name": tool.name, **settings})
    copy = type(tool)(
        wrapped,
        name=tool.name,
        description=tool.description,
        input_schema=tool.input_schema,
        defer_loading=getattr(tool, "_defer_loading", None),
        cache_control=getattr(tool, "_cache_control", None),
        allowed_callers=getattr(tool, "_allowed_callers", None),
        eager_input_streaming=getattr(tool, "_eager_input_streaming", None),
        input_examples=getattr(tool, "_input_examples", None),
        strict=getattr(tool, "_strict", None),
    )
    close = getattr(tool, "close", None)
    if close is not None:
        copy.close = close
    manager = getattr(tool, "_context_manager", None)
    if manager is not None:
        copy._context_manager = manager
    return copy


def call(run: Run, tool: Any, tool_use: Any) -> Any:
    """Call one tool for a `tool_use` block in a hand-written loop, inside its model call id."""
    with run.calling(_call_id(tool_use)):
        return _invoke(tool, _arguments(tool_use))


async def acall(run: Run, tool: Any, tool_use: Any) -> Any:
    """The async form of `call` for one `tool_use` block in a hand-written loop."""
    with run.calling(_call_id(tool_use)):
        result = _invoke(tool, _arguments(tool_use))
        return await result if inspect.isawaitable(result) else result


def tool_runner(run: Run, client: Any, **params: Any) -> Any:
    """Make the Anthropic SDK tool runner and record each tool call's `tool_use` id.

    Pass the same keyword arguments that `client.beta.messages.tool_runner()` takes. The same
    runner is returned, so use it as usual. Streaming runners are not covered.
    """
    _load()
    runner = client.beta.messages.tool_runner(**params)
    original = getattr(runner, "_run_tool", None)
    if original is None:
        raise RuntimeError(
            "this Anthropic SDK version does not expose the tool runner dispatch. "
            "Use the hand-written loop with call() or acall()"
        )
    if inspect.iscoroutinefunction(original):

        async def run_tool_async(tool: Any, tool_use: Any) -> Any:
            with run.calling(_call_id(tool_use)):
                return await original(tool, tool_use)

        runner._run_tool = run_tool_async
    else:

        def run_tool_sync(tool: Any, tool_use: Any) -> Any:
            with run.calling(_call_id(tool_use)):
                return original(tool, tool_use)

        runner._run_tool = run_tool_sync
    return runner


def record(run: Run, *messages: Any, model: str | None = None) -> None:
    """Record the token usage of each message and the final text of the last one.

    Accepts one message, several messages, or one list or tuple of messages.
    """
    for message in messages:
        must_be_there(message, "record(run, ...)")
    found = list(messages)
    if len(found) == 1 and isinstance(found[0], (list, tuple)):
        found = list(found[0])
    for message in found:
        _record_usage(run, message, model)
    if found:
        text = _text(found[-1])
        if text:
            run.final(text)


def _invoke(tool: Any, arguments: Any) -> Any:
    if hasattr(tool, "call"):
        return tool.call(arguments)
    if isinstance(arguments, Mapping):
        return tool(**arguments)
    return tool(arguments)


def _call_id(tool_use: Any) -> str | None:
    value = tool_use.get("id") if isinstance(tool_use, Mapping) else getattr(tool_use, "id", None)
    return value if isinstance(value, str) and value else None


def _arguments(tool_use: Any) -> Any:
    if isinstance(tool_use, Mapping):
        return tool_use.get("input", {})
    return getattr(tool_use, "input", {})


def _text(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if not isinstance(content, (list, tuple)):
        return ""
    parts = []
    for block in content:
        kind = block.get("type") if isinstance(block, Mapping) else getattr(block, "type", None)
        value = block.get("text") if isinstance(block, Mapping) else getattr(block, "text", None)
        if kind == "text" and isinstance(value, str) and value:
            parts.append(value)
    return "\n".join(parts)


def _record_usage(run: Run, message: Any, model: str | None) -> None:
    usage = getattr(message, "usage", None)
    if usage is None:
        return
    name = model or getattr(message, "model", None) or "unknown"
    input_tokens = _number(getattr(usage, "input_tokens", None))
    output_tokens = _number(getattr(usage, "output_tokens", None))
    cached = _number(getattr(usage, "cache_read_input_tokens", None))
    if input_tokens is None and output_tokens is None and cached is None:
        return
    run.usage(
        str(name),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached,
    )


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
