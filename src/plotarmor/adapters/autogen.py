"""Wrap AutoGen AgentChat function tools so PlotArmor records and protects them."""

from __future__ import annotations

import copy
import functools
import inspect
from collections.abc import Mapping
from contextvars import copy_context
from typing import Any, cast

from plotarmor.adapters._common import declarations, missing_extra, take, unknown_declarations
from plotarmor.runtime import Armor, Run, current_run
from plotarmor.runtime.payloads import must_be_there


def _load() -> Any:
    try:
        from autogen_core.tools import BaseTool
    except ImportError as exc:
        raise missing_extra("autogen") from exc
    return BaseTool


def wrap(armor: Armor, tools: Any, declare: Mapping[str, Any] | None = None) -> Any:
    """Wrap AutoGen `FunctionTool` objects or plain functions, and return the same shape.

    A function tool keeps its name, description, schema and cancellation behavior.
    `declare` maps a tool name to what `armor.tool()` takes.
    """
    base_tool = _load()
    pending = declarations(declare)
    if isinstance(tools, Mapping):
        wrapped: dict[Any, Any] = {}
        for key, item in tools.items():
            if isinstance(item, base_tool):
                wrapped[key] = _wrap_tool(armor, item, take(pending, item.name))
            else:
                settings = take(pending, key)
                wrapped[key] = armor.wrap({str(key): item}, declare={str(key): cast(Any, settings)})[key]
        unknown_declarations(pending)
        return wrapped
    if isinstance(tools, (list, tuple)):
        items = []
        for item in tools:
            if isinstance(item, base_tool):
                items.append(_wrap_tool(armor, item, take(pending, item.name)))
            else:
                items.append(armor.tool(item, **take(pending, getattr(item, "__name__", ""))))
        unknown_declarations(pending)
        return type(tools)(items)
    if isinstance(tools, base_tool):
        result = _wrap_tool(armor, tools, take(pending, tools.name))
    else:
        result = armor.tool(tools, **take(pending, getattr(tools, "__name__", "")))
    unknown_declarations(pending)
    return result


def _wrap_tool(armor: Armor, tool: Any, settings: dict[str, Any]) -> Any:
    original = getattr(tool, "_func", None)
    if not callable(original):
        raise TypeError(
            f"{tool.name!r} has no Python function. "
            "Wrap the function before AutoGen makes the tool, or use FunctionTool"
        )
    function = armor.tool(original, **{"name": tool.name, **settings})
    wrapped = copy.copy(tool)
    wrapped._func = function

    async def execute(args: Any, cancellation_token: Any) -> Any:
        target = copy.copy(wrapped)
        if not inspect.iscoroutinefunction(function):
            # AutoGen's sync executor does not copy the caller's context variables.
            target._func = functools.partial(copy_context().run, function)
        return await type(tool).run(target, args, cancellation_token)

    wrapped.run = execute
    native_invoke = wrapped.run_json

    async def invoke(args: Any, cancellation_token: Any, call_id: str | None = None) -> Any:
        run = current_run()
        if run is not None and isinstance(call_id, str) and call_id:
            with run.calling(call_id):
                return await native_invoke(args, cancellation_token, call_id=call_id)
        return await native_invoke(args, cancellation_token, call_id=call_id)

    wrapped.run_json = invoke
    return wrapped


def record(run: Run, result: Any, *, model: str | None = None) -> None:
    """Record message token usage and the final text of an AutoGen `TaskResult`."""
    must_be_there(result, "record(run, ...)")
    messages = getattr(result, "messages", ())
    for message in messages:
        usage = getattr(message, "models_usage", None)
        if usage is None:
            continue
        input_tokens = _number(getattr(usage, "prompt_tokens", None))
        output_tokens = _number(getattr(usage, "completion_tokens", None))
        if input_tokens is not None or output_tokens is not None:
            run.usage(model or "unknown", input_tokens=input_tokens, output_tokens=output_tokens)
    if messages:
        final = messages[-1]
        if getattr(final, "source", None) not in ("user", "system"):
            content = getattr(final, "content", None)
            if isinstance(content, str):
                run.final(content)


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
