"""Provider clients using only the Python standard library."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens

    def to_dict(self) -> dict[str, int | None]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


@dataclass(frozen=True, slots=True)
class ModelResponse:
    text: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: TokenUsage | None = None
    model_id: str | None = None
    finish_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "usage": None if self.usage is None else self.usage.to_dict(),
            "model_id": self.model_id,
            "finish_reason": self.finish_reason,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ModelResponse":
        usage = value.get("usage")
        return cls(
            value.get("text"),
            tuple(
                ToolCall(str(item.get("id", f"call-{i + 1}")), str(item["name"]), item.get("arguments", {}))
                for i, item in enumerate(value.get("tool_calls") or ())
            ),
            None if usage is None else TokenUsage(usage.get("input_tokens"), usage.get("output_tokens")),
            value.get("model_id"),
            value.get("finish_reason"),
        )


class ModelClient(Protocol):
    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None = None) -> ModelResponse:
        ...


class ModelClientError(RuntimeError):
    """A provider request failed without retaining credentials in its text."""


def _usage(value: Any, input_names: tuple[str, ...], output_names: tuple[str, ...]) -> TokenUsage | None:
    if not isinstance(value, Mapping):
        return None
    def get(names: tuple[str, ...]) -> int | None:
        for name in names:
            if value.get(name) is not None:
                try:
                    return int(value[name])
                except (TypeError, ValueError):
                    return None
        return None
    result = TokenUsage(get(input_names), get(output_names))
    return result if result.input_tokens is not None or result.output_tokens is not None else None


def _json_error(status: int, body: bytes) -> str:
    try:
        data = json.loads(body.decode("utf-8", "replace"))
        error = data.get("error") if isinstance(data, Mapping) else None
        if isinstance(error, Mapping) and error.get("message"):
            return f"provider returned HTTP {status}: {error['message']}"
        if isinstance(error, str):
            return f"provider returned HTTP {status}: {error}"
    except (ValueError, UnicodeError):
        pass


@dataclass(frozen=True, slots=True)
class ModelClientSettings:
    """Provider selection without putting credentials in configuration."""

    provider: str
    endpoint: str
    model: str
    api_key_env: str | None = None
    timeout: float = 30.0
    retries: int = 2


def create_client(settings: ModelClientSettings | Mapping[str, Any]) -> ModelClient:
    """Build the selected provider client from settings and environment key names."""
    if not isinstance(settings, ModelClientSettings):
        settings = ModelClientSettings(**dict(settings))
    provider = settings.provider.lower().replace("_", "-")
    kwargs = {"timeout": settings.timeout, "retries": settings.retries}
    if provider in {"openai", "openai-compatible", "openai-compatible-chat"}:
        return OpenAIChatClient(settings.endpoint, settings.model, settings.api_key_env or "OPENAI_API_KEY", **kwargs)
    if provider in {"anthropic", "anthropic-messages"}:
        return AnthropicMessagesClient(settings.endpoint, settings.model, settings.api_key_env or "ANTHROPIC_API_KEY", **kwargs)
    raise ValueError(f"unknown model provider {settings.provider!r}")
    return f"provider returned HTTP {status}"


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[redacted]") if secret else text


class _HTTPClient:
    def __init__(self, endpoint: str, model: str, api_key_env: str, timeout: float = 30.0, retries: int = 2) -> None:
        self.endpoint, self.model, self.api_key_env = endpoint, model, api_key_env
        self.timeout, self.retries = timeout, max(0, retries)

    def _post(self, payload: Mapping[str, Any], headers: Mapping[str, str], auth_header: str = "Authorization") -> Mapping[str, Any]:
        key = os.environ.get(self.api_key_env)
        if not key:
            raise ModelClientError(f"missing API key environment variable {self.api_key_env}")
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers, auth_header: key if auth_header.lower() == "x-api-key" else f"Bearer {key}"},
            method="POST",
        )
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                if not isinstance(data, Mapping):
                    raise ModelClientError("provider returned a non-object JSON response")
                return data
            except urllib.error.HTTPError as error:
                if error.code < 500 or attempt == self.retries:
                    raise ModelClientError(_redact(_json_error(error.code, error.read()), key)) from None
                last = error
            except (urllib.error.URLError, TimeoutError, TimeoutError) as error:
                last = error
                if attempt == self.retries:
                    raise ModelClientError("provider request timed out or failed after retries") from None
            except (ValueError, UnicodeError):
                raise ModelClientError("provider returned invalid JSON") from None
            if attempt < self.retries:
                time.sleep(min(0.25 * (2**attempt), 2.0))
        raise ModelClientError("provider request failed") from last


class OpenAIChatClient(_HTTPClient):
    """OpenAI-compatible ``/chat/completions`` client."""

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None = None) -> ModelResponse:
        payload: dict[str, Any] = {"model": self.model, "messages": list(messages)}
        if tools is not None:
            payload["tools"] = list(tools)
        data = self._post(payload, {"X-Model-Provider": "openai-compatible"})
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        calls = []
        for index, call in enumerate(message.get("tool_calls") or ()):
            function = call.get("function") or {}
            arguments: Any = function.get("arguments", {})
            try:
                arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
            except ValueError:
                pass
            calls.append(ToolCall(str(call.get("id", f"call-{index + 1}")), str(function.get("name", "")), arguments))
        return ModelResponse(
            message.get("content"), tuple(calls), _usage(data.get("usage"), ("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")),
            data.get("model", self.model), choice.get("finish_reason"),
        )


class AnthropicMessagesClient(_HTTPClient):
    """Anthropic Messages API client, with a provider-neutral response."""

    def __init__(self, endpoint: str, model: str, api_key_env: str = "ANTHROPIC_API_KEY", **kwargs: Any) -> None:
        super().__init__(endpoint, model, api_key_env, **kwargs)

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None = None) -> ModelResponse:
        system = None
        converted = []
        for message in messages:
            if message.get("role") == "system":
                system = message.get("content")
            else:
                converted.append(dict(message))
        payload: dict[str, Any] = {"model": self.model, "max_tokens": 4096, "messages": converted}
        if system is not None:
            payload["system"] = system
        if tools is not None:
            payload["tools"] = [self._anthropic_tool(tool) for tool in tools]
        data = self._post(payload, {"anthropic-version": "2023-06-01"}, auth_header="x-api-key")
        calls: list[ToolCall] = []
        texts: list[str] = []
        for item in data.get("content") or ():
            if item.get("type") == "text":
                texts.append(item.get("text", ""))
            elif item.get("type") == "tool_use":
                calls.append(ToolCall(str(item.get("id", f"call-{len(calls) + 1}")), str(item.get("name", "")), item.get("input", {})))
        return ModelResponse("".join(texts) or None, tuple(calls), _usage(data.get("usage"), ("input_tokens",), ("output_tokens",)), data.get("model", self.model), data.get("stop_reason"))

    @staticmethod
    def _anthropic_tool(tool: Mapping[str, Any]) -> dict[str, Any]:
        if tool.get("input_schema") is not None:
            return dict(tool)
        function = tool.get("function") or tool
        return {
            "name": function.get("name", ""),
            "description": function.get("description", ""),
            "input_schema": function.get("parameters", {"type": "object"}),
        }


class ScriptedClient:
    """A no-network client backed by responses or a conversation function."""

    def __init__(self, responses: Sequence[ModelResponse | Mapping[str, Any]] | None = None, responder: Callable[..., ModelResponse | Mapping[str, Any]] | None = None) -> None:
        if responses is None and responder is None:
            raise ValueError("provide responses or responder")
        self._responses = [r if isinstance(r, ModelResponse) else ModelResponse.from_dict(r) for r in responses or ()]
        self._responder, self.messages = responder, []

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None = None) -> ModelResponse:
        self.messages = [dict(message) for message in messages]
        if self._responder is not None:
            try:
                response = self._responder(self.messages, tools)
            except TypeError:
                response = self._responder(self.messages)
            return response if isinstance(response, ModelResponse) else ModelResponse.from_dict(response)
        if not self._responses:
            raise ModelClientError("scripted client ran out of responses")
        return self._responses.pop(0)
