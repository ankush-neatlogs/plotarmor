"""Wrap CrewAI function tools so PlotArmor records and protects them."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any, cast

from plotarmor.adapters._common import declarations, missing_extra, take, unknown_declarations
from plotarmor.runtime import Armor, Run
from plotarmor.runtime.payloads import must_be_there


def _load() -> Any:
    try:
        from crewai.tools import BaseTool
    except ImportError as exc:
        raise missing_extra("crewai") from exc
    return BaseTool


def wrap(armor: Armor, tools: Any, declare: Mapping[str, Any] | None = None) -> Any:
    """Wrap CrewAI function tools or plain functions, and return the same shape.

    A function tool keeps its name, description, schemas and execution settings.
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
    original = getattr(tool, "func", None)
    if not callable(original):
        raise TypeError(
            f"{tool.name!r} has no Python function. "
            "Wrap the function before CrewAI makes the tool, or use crewai.tools.tool"
        )
    function = armor.tool(original, **{"name": tool.name, **settings})
    wrapped = tool.model_copy(update={"func": function})
    if inspect.iscoroutinefunction(function):
        convert = wrapped.to_structured_tool

        def to_structured_tool() -> Any:
            structured = convert()
            # CrewAI's default conversion hides an async function behind a sync method.
            structured.func = function
            return structured

        object.__setattr__(wrapped, "to_structured_tool", to_structured_tool)
    return wrapped


def record(run: Run, result: Any, *, model: str | None = None) -> None:
    """Record final text and token usage from `CrewOutput` or `LiteAgentOutput`.

    CrewAI's ReAct tool calls have no model call id. Their PlotArmor call ids remain distinct.
    A custom dispatcher can supply a model call id with `run.calling(id)`.
    """
    must_be_there(result, "record(run, ...)")
    final = getattr(result, "raw", None)
    if final is not None:
        run.final(final)
    usage = getattr(result, "usage_metrics", None)
    if not isinstance(usage, Mapping) or not usage:
        return
    counts = tuple(_number(usage.get(key)) for key in ("prompt_tokens", "completion_tokens", "cached_prompt_tokens"))
    if any(value is not None for value in counts):
        run.usage(model or "unknown", input_tokens=counts[0], output_tokens=counts[1], cached_input_tokens=counts[2])


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
