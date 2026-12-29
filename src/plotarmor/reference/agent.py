"""The loop that most agent frameworks run: ask the model, call the tools it wants, ask again.

It has no protection against a repeated write. That is what makes it a fair subject.
"""

from __future__ import annotations

import contextvars
import json
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from plotarmor.models import ModelClient, ModelResponse, ToolCall

SYSTEM_PROMPT = (
    "You are a customer support agent of an online shop. Use the tools to look things up and to do "
    "what the customer asks for, if it is allowed. When you are finished, tell the customer in one "
    "or two sentences what you did."
)


class AgentTool(Protocol):
    """What the agent needs of a tool. `call` takes the arguments as keywords."""

    @property
    def name(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def input_schema(self) -> Mapping[str, Any]: ...
    @property
    def call(self) -> Callable[..., Any]: ...


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    input_schema: Mapping[str, Any]
    call: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class AgentRun:
    """`text` is the last thing that the model said, and only its own words. `stopped` says why the
    run ended: only `answered` is an answer. `turns` holds each response, with its usage."""

    text: str | None
    stopped: Literal["answered", "refused", "step_limit", "length"]
    messages: tuple[dict[str, Any], ...]
    turns: tuple[ModelResponse, ...]


class SupportAgent:
    def __init__(
        self,
        model: ModelClient,
        tools: Sequence[AgentTool] = (),
        *,
        max_steps: int = 10,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be 1 or more.")
        self._model, self._max_steps, self._system_prompt = model, max_steps, system_prompt
        self._tools = {tool.name: tool for tool in tools}
        if len(self._tools) != len(tools):
            raise ValueError("Two tools have the same name.")

    def run(self, request: str) -> AgentRun:
        """Answer one message of a customer. A ModelError ends the run and reaches the caller; an
        error of a tool goes to the model."""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": request},
        ]
        schemas = [
            {"name": t.name, "description": t.description, "input_schema": dict(t.input_schema)}
            for t in self._tools.values()
        ]
        turns: list[ModelResponse] = []

        def end(stopped: Literal["answered", "refused", "step_limit", "length"]) -> AgentRun:
            return AgentRun(turns[-1].text, stopped, tuple(messages), tuple(turns))

        for _ in range(self._max_steps):
            response = self._model.complete(messages, schemas)
            turns.append(response)
            messages.append(response.message())
            if response.finish_reason == "refusal":
                return end("refused")
            if response.finish_reason == "length":
                return end("length")  # the arguments of a call may be cut off too
            if not response.tool_calls:
                return end("answered")
            messages.extend(self._call_all(response.tool_calls))
        return end("step_limit")

    def _call_all(self, calls: Sequence[ToolCall]) -> list[dict[str, Any]]:
        if len(calls) == 1:
            return [self._call(calls[0])]
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            # Like asyncio.to_thread: a tool sees the context variables of the caller.
            running = [pool.submit(contextvars.copy_context().run, self._call, call) for call in calls]
            return [future.result() for future in running]

    def _call(self, call: ToolCall) -> dict[str, Any]:
        failed = True
        if (tool := self._tools.get(call.name)) is None:
            content = f"Error: there is no tool {call.name!r}. Tools: {', '.join(self._tools) or 'none'}."
        elif not isinstance(call.arguments, dict):
            content = "Error: the arguments are not a JSON object."
        else:
            try:
                result = tool.call(**call.arguments)
                content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
                failed = False
            except Exception as error:
                # As a client library shows it: what went wrong, without the name of a class.
                said = str(error).strip() or "the tool failed"
                content = f"Error: {said}" + ("" if said.endswith((".", "!", "?")) else ".")
        return {"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content, "is_error": failed}
