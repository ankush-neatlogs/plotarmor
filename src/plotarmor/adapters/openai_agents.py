"""Wrap OpenAI Agents SDK function tools so PlotArmor records and protects them."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, cast

from plotarmor.adapters._common import declarations, missing_extra, take, unknown_declarations
from plotarmor.runtime import Armor, Run, current_run
from plotarmor.runtime.payloads import must_be_there


def _load() -> tuple[Any, Any]:
    try:
        from agents import FunctionTool, function_tool
    except ImportError as exc:
        raise missing_extra("openai-agents") from exc
    return FunctionTool, function_tool


def wrap(
    armor: Armor,
    tools: Any,
    declare: Mapping[str, Any] | None = None,
) -> Any:
    """Wrap OpenAI Agents `FunctionTool` objects or plain functions, and return the same shape.

    A `FunctionTool` keeps its name, description and parameter schema. `declare` maps a tool
    name to what `armor.tool()` takes.
    """
    function_tool_cls, function_tool = _load()
    pending = declarations(declare)
    if isinstance(tools, Mapping):
        wrapped: dict[Any, Any] = {}
        for key, item in tools.items():
            if isinstance(item, function_tool_cls):
                wrapped[key] = _wrap_tool(armor, item, take(pending, item.name), function_tool)
            else:
                settings = take(pending, key)
                wrapped[key] = armor.wrap({str(key): item}, declare={str(key): cast(Any, settings)})[key]
        unknown_declarations(pending)
        return wrapped
    if isinstance(tools, (list, tuple)):
        items = []
        for item in tools:
            if isinstance(item, function_tool_cls):
                items.append(_wrap_tool(armor, item, take(pending, item.name), function_tool))
            else:
                name = getattr(item, "__name__", "")
                items.append(armor.tool(item, **take(pending, name)))
        unknown_declarations(pending)
        return type(tools)(items)
    if isinstance(tools, function_tool_cls):
        result = _wrap_tool(armor, tools, take(pending, tools.name), function_tool)
    else:
        result = armor.tool(tools, **take(pending, getattr(tools, "__name__", "")))
    unknown_declarations(pending)
    return result


def _wrap_tool(armor: Armor, tool: Any, settings: dict[str, Any], function_tool: Any) -> Any:
    try:
        original = tool.__wrapped__
    except AttributeError as exc:
        raise TypeError(
            f"{getattr(tool, 'name', tool)!r} is not a function tool made with function_tool. "
            "Wrap its Python function, or make the tool with function_tool"
        ) from exc
    wrapped = armor.tool(original, **{"name": tool.name, **settings})
    options: dict[str, Any] = {
        "name_override": tool.name,
        "description_override": tool.description,
        "strict_mode": tool.strict_json_schema,
    }
    if not getattr(tool, "_use_default_failure_error_function", True):
        options["failure_error_function"] = getattr(tool, "_failure_error_function", None)
    if getattr(tool, "allowed_callers", None) is not None:
        options["allowed_callers"] = tool.allowed_callers
    if getattr(tool, "output_json_schema", None) is not None:
        options["output_json_schema"] = tool.output_json_schema
    proxy = function_tool(wrapped, **options)
    original_invoke = proxy.on_invoke_tool

    async def invoke(ctx: Any, input: str) -> Any:
        run = current_run()
        call_id = getattr(ctx, "tool_call_id", None)
        if run is not None and isinstance(call_id, str) and call_id:
            with run.calling(call_id):
                return await original_invoke(ctx, input)
        return await original_invoke(ctx, input)

    final = copy.copy(tool)
    final.on_invoke_tool = invoke
    final.params_json_schema = tool.params_json_schema
    return final


def record(run: Run, result: Any, *, model: str | None = None) -> None:
    """Record the token usage and the final output of an OpenAI Agents `RunResult`.

    `model` names the model when the agent does not carry its name.
    """
    must_be_there(result, "record(run, ...)")
    final_output = getattr(result, "final_output", None)
    if final_output is not None:
        run.final(final_output)
    wrapper = getattr(result, "context_wrapper", None)
    usage = getattr(wrapper, "usage", None)
    if usage is None:
        return
    name = model or _model_name(getattr(result, "last_agent", None)) or "unknown"
    entries = getattr(usage, "request_usage_entries", None) or ()
    if entries:
        for entry in entries:
            _record_usage(
                run,
                name,
                getattr(entry, "input_tokens", None),
                getattr(entry, "output_tokens", None),
                None,
            )
        return
    details = getattr(usage, "input_tokens_details", None)
    cached = getattr(details, "cached_tokens", None)
    _record_usage(
        run,
        name,
        getattr(usage, "input_tokens", None),
        getattr(usage, "output_tokens", None),
        cached,
    )


def _model_name(agent: Any) -> str | None:
    model = getattr(agent, "model", None) if agent is not None else None
    return model if isinstance(model, str) else None


def _record_usage(
    run: Run,
    model: str,
    input_tokens: Any,
    output_tokens: Any,
    cached_input_tokens: Any,
) -> None:
    given = _number(input_tokens), _number(output_tokens), _number(cached_input_tokens)
    if all(value is None for value in given):
        return
    run.usage(
        model,
        input_tokens=given[0],
        output_tokens=given[1],
        cached_input_tokens=given[2],
    )


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
