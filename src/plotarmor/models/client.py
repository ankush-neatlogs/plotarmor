"""What a model client takes and returns, and a client that a test scripts.

A conversation is a list of plain dictionaries, the same for every provider:

    {"role": "system" | "user", "content": "..."}
    {"role": "assistant", "content": "..." or None, "tool_calls": [{"id", "name", "arguments"}]}
    {"role": "tool", "tool_call_id": "...", "name": "...", "content": "...", "is_error": False}

A tool is {"name", "description", "input_schema"}, where the last one is a JSON schema.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Protocol

Message = Mapping[str, Any]
ToolSchema = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """`arguments` is the text as the model wrote it if that is not a JSON object."""

    id: str
    name: str
    arguments: dict[str, Any] | str


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """None is unknown, never zero. `input_tokens` includes the cached ones, and `output_tokens` the
    ones for reasoning."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_microusd: int | None = None  # what the provider itself says that this answer cost, if it says so


@dataclass(frozen=True, slots=True)
class ModelResponse:
    """`model_id` is what the provider says that it ran, None if it does not say.

    `finish_reason` is `stop`, `tool_calls`, `length` or `refusal`, the provider's own word for
    anything else, or None. `state` is what the provider wants back unchanged in the next request.
    `failed_attempts` came before this answer. They may be billed, and `usage` does not hold them.
    """

    text: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: TokenUsage = TokenUsage()
    model_id: str | None = None
    finish_reason: str | None = None
    state: Any = None
    failed_attempts: int = 0
    provider: str | None = None  # who served the answer, where one address stands for several providers

    def message(self) -> dict[str, Any]:
        """This response as the next message of the conversation."""
        message: dict[str, Any] = {"role": "assistant", "content": self.text}
        if self.tool_calls:
            message["tool_calls"] = [asdict(call) for call in self.tool_calls]
        if self.state is not None:
            message["state"] = self.state
        return message

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ModelResponse:
        calls = tuple(ToolCall(**call) for call in value["tool_calls"])
        return cls(**{**value, "tool_calls": calls, "usage": TokenUsage(**value["usage"])})


class ModelError(RuntimeError):
    """The model gave no usable answer. The message never holds a key.

    `kind` is `no_key`, `auth`, `rate_limit`, `timeout`, `network`, `http`, `bad_response`,
    `script_ended`, or `provider_failed`: a status of 5xx, an answer that was cut off, or an error in
    the middle of one. `status` is the HTTP status if there was one.
    """

    def __init__(self, kind: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.kind, self.status = kind, status


class ModelClient(Protocol):
    @property
    def about(self) -> Mapping[str, Any]:
        """Which model this is and with which options, for the recording. No secrets."""

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSchema] = ()) -> ModelResponse:
        """One turn of the model. Safe to call from many threads. Raises ModelError."""


def json_copy(value: Any) -> Any:
    """A copy that shares nothing with a conversation that goes on. Tuples become lists."""
    return json.loads(json.dumps(value))


Script = Callable[[list[dict[str, Any]], list[dict[str, Any]]], ModelResponse]


class ScriptedClient:
    """Answers with the given responses in order, or with a function of the messages and the tools.

    `requests` holds what it was asked.
    """

    about: Mapping[str, Any] = {"api": "scripted", "model": "scripted"}

    def __init__(self, script: Sequence[ModelResponse] | Script) -> None:
        self._script = script
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSchema] = ()) -> ModelResponse:
        request = json_copy({"messages": list(messages), "tools": list(tools)})
        with self._lock:
            index = len(self.requests)
            self.requests.append(request)
        if callable(self._script):
            return self._script(json_copy(request["messages"]), json_copy(request["tools"]))
        if index >= len(self._script):
            raise ModelError("script_ended", f"The script has {len(self._script)} responses, and this is request {index + 1}.")
        return self._script[index]
