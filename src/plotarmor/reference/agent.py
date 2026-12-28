"""Reference tool-calling agent used as a customer-support baseline."""

from __future__ import annotations

import inspect
import json
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from plotarmor.models import ModelClient, ModelResponse, ToolCall


@dataclass(frozen=True, slots=True)
class ToolSpec:
    function: Callable[..., Any]
    schema: Mapping[str, Any]
    timeout: float | None = None

    def as_model_tool(self, name: str) -> dict[str, Any]:
        schema = dict(self.schema)
        # Accept either a complete OpenAI tool declaration or the JSON schema itself.
        if schema.get("type") == "function" and "function" in schema:
            return schema
        return {"type": "function", "function": {"name": name, **schema}}


@dataclass(frozen=True, slots=True)
class AgentRun:
    text: str
    steps: int
    messages: tuple[dict[str, Any], ...]


class StepLimitExceeded(RuntimeError):
    def __init__(self, limit: int, messages: Sequence[Mapping[str, Any]]) -> None:
        super().__init__(f"reference agent reached its step limit ({limit})")
        self.limit, self.messages = limit, tuple(dict(message) for message in messages)


def _normalize_tools(tools: Mapping[str, Any]) -> dict[str, ToolSpec]:
    normalized: dict[str, ToolSpec] = {}
    for name, value in tools.items():
        if isinstance(value, ToolSpec):
            normalized[name] = value
            continue
        function: Callable[..., Any]
        schema: Mapping[str, Any]
        timeout: float | None = None
        if callable(value):
            function = value
            schema = getattr(value, "schema", {"description": "", "parameters": {"type": "object"}})
        elif isinstance(value, Mapping):
            function = value.get("function") or value.get("callable") or value.get("handler")
            schema = value.get("schema") or value.get("parameters") or value.get("function_schema") or {}
            timeout_value = value.get("timeout") or value.get("timeout_seconds")
            timeout = float(timeout_value) if timeout_value is not None else None
            if not callable(function):
                raise TypeError(f"tool {name!r} must provide a callable")
        elif isinstance(value, (tuple, list)) and len(value) == 2 and callable(value[0]):
            function, schema = value
        else:
            raise TypeError(f"tool {name!r} must be a callable, ToolSpec or (callable, schema)")
        normalized[name] = ToolSpec(function, schema, timeout)
    return normalized


def _invoke(function: Callable[..., Any], arguments: dict[str, Any]) -> Any:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return function(**arguments)
    parameters = tuple(signature.parameters.values())
    if len(parameters) == 1 and parameters[0].name in {"arguments", "args", "params", "input"}:
        return function(arguments)
    return function(**arguments)


class ReferenceAgent:
    """Run a normal model/tool loop without knowledge of PlotArmor internals."""

    def __init__(self, model: ModelClient, tools: Mapping[str, Any] | None = None, *, max_steps: int = 8, system_prompt: str | None = None) -> None:
        self.model = model
        self.tools = _normalize_tools(tools or {})
        self.max_steps = max_steps
        self.system_prompt = system_prompt or "You are a helpful customer support agent. Use tools when needed and answer the customer clearly."

    def run(self, task: str) -> str:
        return self.run_result(task).text

    def run_result(self, task: str) -> AgentRun:
        messages: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt}, {"role": "user", "content": task}]
        schemas = [spec.as_model_tool(name) for name, spec in self.tools.items()]
        for step in range(1, self.max_steps + 1):
            response = self.model.complete(messages, schemas)
            if not response.tool_calls:
                text = response.text or ""
                return AgentRun(text, step, tuple(dict(message) for message in messages))
            assistant = {"role": "assistant", "content": response.text, "tool_calls": [call.to_dict() for call in response.tool_calls]}
            messages.append(assistant)
            messages.extend(self._run_tools(response.tool_calls))
        raise StepLimitExceeded(self.max_steps, messages)

    def _run_tools(self, calls: Sequence[ToolCall]) -> list[dict[str, Any]]:
        # One executor means a model turn's independent calls can proceed together.
        executor = ThreadPoolExecutor(max_workers=max(1, len(calls)))
        futures: list[tuple[ToolCall, Future[Any], ToolSpec | None]] = []
        for call in calls:
            spec = self.tools.get(call.name)
            if spec is None:
                future: Future[Any] = Future()
                future.set_exception(KeyError(f"unknown tool {call.name!r}"))
            else:
                try:
                    arguments = call.arguments if isinstance(call.arguments, dict) else json.loads(call.arguments)
                    if not isinstance(arguments, dict):
                        raise ValueError("arguments must be a JSON object")
                    future = executor.submit(_invoke, spec.function, arguments)
                except (TypeError, ValueError, json.JSONDecodeError) as error:
                    future = Future()
                    future.set_exception(ValueError(f"malformed tool arguments: {error}"))
            futures.append((call, future, spec))
        results: list[dict[str, Any]] = []
        for call, future, spec in futures:
            try:
                result = future.result(timeout=spec.timeout if spec else None)
                content = json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str)
            except FutureTimeout:
                future.cancel()
                content = json.dumps({"ok": False, "error": {"type": "timeout", "message": "tool timed out"}})
            except Exception as error:  # tool failures are ordinary model-visible results
                kind = "unknown_tool" if isinstance(error, KeyError) else "timeout" if isinstance(error, TimeoutError) else "tool_error"
                content = json.dumps({"ok": False, "error": {"type": kind, "message": str(error)}})
            results.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content})
        executor.shutdown(wait=False, cancel_futures=True)
        return results
