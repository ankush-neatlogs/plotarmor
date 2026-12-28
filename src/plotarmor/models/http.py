"""Live models: OpenAI-compatible chat completions and Anthropic messages."""

from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .client import Message, ModelError, ModelResponse, TokenUsage, ToolCall, ToolSchema

_DEFAULTS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
}
_RETRY_STATUS = {408, 409, 429}  # and every 5xx
_MAX_WAIT_S = 30.0


@dataclass(frozen=True, slots=True)
class ModelSettings:
    """`key_env` names the environment variable that holds the key. An empty name sends no key, for
    a local server. `timeout_s` is how long one attempt may wait for data. `options` goes into the
    request as it is, such as {"max_tokens": 1000}, and into a recording, so never put a secret there.
    """

    api: Literal["openai", "anthropic"]
    model: str
    base_url: str | None = None
    key_env: str | None = None
    timeout_s: float = 60.0
    retries: int = 2
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.api not in _DEFAULTS:
            raise ValueError(f"api is {self.api!r}. Use one of: {', '.join(_DEFAULTS)}.")
        if not self.model:
            raise ValueError("model is empty. Name the model to use.")
        if self.timeout_s <= 0 or self.retries < 0:
            raise ValueError("timeout_s must be over 0, and retries 0 or more.")
        if taken := {"model", "messages", "tools", "system", "stream"} & set(self.options):
            raise ValueError(f"options may not hold {', '.join(sorted(taken))}: the client sets it.")
        url = urllib.parse.urlsplit(self.base_url or "https://default")
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and local)):
            raise ValueError("base_url must start with https://, or http:// for this machine only.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the key on to wherever the redirect points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class HttpModel:
    """Calls the provider. Tries again after a timeout, a lost connection and the statuses 408, 409,
    429 and 5xx, and raises ModelError for the last failure. An attempt that timed out may still be
    billed, and its usage is not known."""

    def __init__(self, settings: ModelSettings) -> None:
        self.settings = settings
        base_url, key_env = _DEFAULTS[settings.api]
        path = "/chat/completions" if settings.api == "openai" else "/messages"
        self._url = (settings.base_url or base_url).rstrip("/") + path
        self._key_env = key_env if settings.key_env is None else settings.key_env
        handlers: list[Any] = [_NoRedirect]
        if urllib.parse.urlsplit(self._url).scheme == "http":
            # A proxy would read the key of a plain request. For https it only sees a tunnel.
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    @property
    def about(self) -> Mapping[str, Any]:
        return {"api": self.settings.api, "model": self.settings.model, "options": dict(self.settings.options)}

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSchema] = ()) -> ModelResponse:
        openai = self.settings.api == "openai"
        body = {
            "model": self.settings.model,
            **(_to_openai(messages, tools) if openai else _to_anthropic(messages, tools)),
            **self.settings.options,
        }
        key = self._key()
        data = self._post(json.dumps(body).encode(), key)
        try:
            # A server that leaves out the id of a call gets one that no other turn has.
            spare = f"call_{len(messages)}"
            response = _from_openai(data, spare) if openai else _from_anthropic(data, spare)
            return _hide_in_response(key, response)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            pass
        raise ModelError("bad_response", f"The answer of the provider does not have the form of the {self.settings.api} API.")

    def _key(self) -> str:
        if not self._key_env:
            return ""
        key = os.environ.get(self._key_env, "").strip()
        if not key:
            raise ModelError("no_key", f"Set the environment variable {self._key_env} to the API key.")
        # http.client would quote a key with a line break in it in its own exception.
        if not (key.isascii() and key.isprintable()):
            raise ModelError("no_key", f"{self._key_env} holds characters that an API key cannot have.")
        return key

    def _post(self, body: bytes, key: str) -> Any:
        headers = {"Content-Type": "application/json", "User-Agent": "plotarmor"}
        if self.settings.api == "anthropic":
            headers["anthropic-version"] = "2023-06-01"
        if key and self.settings.api == "anthropic":
            headers["x-api-key"] = key
        elif key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(self._url, body, headers)
        attempt = 0
        while True:
            answer, wait = self._attempt(request, key)
            if not isinstance(answer, ModelError):
                return answer
            if wait is None or attempt == self.settings.retries:
                raise answer
            time.sleep(min(max(wait, 0.5 * 2**attempt), _MAX_WAIT_S))
            attempt += 1

    def _attempt(self, request: urllib.request.Request, key: str) -> tuple[Any, float | None]:
        """The parsed answer, or an error with the least seconds to wait, None if trying again is no use."""
        seconds = self.settings.timeout_s
        try:
            with self._opener.open(request, timeout=seconds) as response:
                return json.loads(response.read()), None
        except urllib.error.HTTPError as error:
            with error:
                return _http_error(error, key)
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
                return ModelError("timeout", f"The provider did not answer within {seconds:g} seconds."), 0.0
            return ModelError("network", f"The connection to the provider failed ({type(error).__name__})."), 0.0
        except ValueError:
            return ModelError("bad_response", "The answer of the provider is not JSON."), None


def _hide(key: str, value: Any) -> Any:
    """The value without the key in any of its texts: whole, with \\u escapes, or shortened by the
    provider as in "sk-a***wxyz". A provider should never send it back, but some do in errors."""
    if not key:
        return value
    if isinstance(value, dict):
        return {_hide(key, name): _hide(key, item) for name, item in value.items()}
    if isinstance(value, list):
        return [_hide(key, item) for item in value]
    if not isinstance(value, str):
        return value
    # Arguments that are not valid JSON stay raw text, so their escapes were never decoded.
    whole = "".join(rf"(?:\\*{re.escape(char)}|\\+u(?i:{ord(char):04x}))" for char in key)
    starts = "|".join(re.escape(key[:n]) for n in range(len(key), 2, -1))
    ends = "|".join(re.escape(key[n:]) for n in range(len(key)))
    long_ends = "|".join(re.escape(key[n:]) for n in range(len(key) - 2))
    gap = r"(?:[*•…]+|\.{3,})"
    shortened = rf"|(?:{starts}){gap}(?:{ends})?|{gap}(?:{long_ends})" if len(key) > 2 else ""
    return re.sub(whole + shortened, "[key]", value)


def _hide_in_response(key: str, response: ModelResponse) -> ModelResponse:
    return replace(
        response,
        text=_hide(key, response.text),
        tool_calls=tuple(
            ToolCall(_hide(key, c.id), _hide(key, c.name), _hide(key, c.arguments)) for c in response.tool_calls
        ),
        model_id=_hide(key, response.model_id),
        finish_reason=_hide(key, response.finish_reason),
        state=_hide(key, response.state),
    )


def _http_error(error: urllib.error.HTTPError, key: str) -> tuple[ModelError, float | None]:
    status = error.code
    if status in (401, 403):
        # Providers quote parts of the key in these messages, so theirs is not passed on.
        return ModelError("auth", f"The provider refused the key (HTTP {status}). Check the key and its access.", status), None
    detail = ""
    try:
        said = json.loads(error.read())["error"]
        said = said["message"] if isinstance(said, dict) else said
        detail = ": " + _hide(key, str(said))[:500]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    failure = ModelError("rate_limit" if status == 429 else "http", f"The provider answered HTTP {status}{detail}", status)
    if status not in _RETRY_STATUS and status < 500:
        return failure, None
    wait = error.headers.get("Retry-After", "")
    return failure, float(wait) if wait.isascii() and wait.isdigit() else 0.0


def _count(usage: Any, *path: str) -> int | None:
    for name in path:
        usage = usage.get(name) if isinstance(usage, dict) else None
    return usage if type(usage) is int and usage >= 0 else None


def _text(value: Any) -> str | None:
    if value is not None and not isinstance(value, str):
        raise TypeError("text expected")
    return value or None


# --- OpenAI-compatible chat completions ----------------------------------------------------------


def _to_openai(messages: Sequence[Message], tools: Sequence[ToolSchema]) -> dict[str, Any]:
    out = []
    for message in messages:
        if message["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": message["content"]})
        elif calls := message.get("tool_calls"):
            sent = [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": call["arguments"] if isinstance(call["arguments"], str) else json.dumps(call["arguments"]),
                    },
                }
                for call in calls
            ]
            out.append({"role": "assistant", "content": message["content"], "tool_calls": sent})
        else:
            out.append({"role": message["role"], "content": message["content"] or ""})
    body: dict[str, Any] = {"messages": out}
    if tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
            }
            for t in tools
        ]
    return body


def _arguments(text: Any) -> dict[str, Any] | str:
    if isinstance(text, dict):  # some compatible servers send the object itself
        return text
    try:
        value = json.loads(text)
    except ValueError:
        return str(text)
    return value if isinstance(value, dict) else str(text)


def _from_openai(data: Any, spare: str) -> ModelResponse:
    choice = data["choices"][0]
    message, usage = choice["message"], data.get("usage")
    calls = tuple(
        ToolCall(call.get("id") or f"{spare}_{i}", call["function"]["name"], _arguments(call["function"]["arguments"]))
        for i, call in enumerate(message.get("tool_calls") or ())
    )
    refusal, reason = _text(message.get("refusal")), choice.get("finish_reason")
    return ModelResponse(
        text=refusal or _text(message.get("content")),
        tool_calls=calls,
        usage=TokenUsage(
            _count(usage, "prompt_tokens"),
            _count(usage, "completion_tokens"),
            _count(usage, "prompt_tokens_details", "cached_tokens"),
        ),
        model_id=data.get("model"),
        finish_reason="refusal" if refusal or reason == "content_filter" else reason,
    )


# --- Anthropic messages --------------------------------------------------------------------------

_ANTHROPIC_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length"}


def _to_anthropic(messages: Sequence[Message], tools: Sequence[ToolSchema]) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    for message in messages:
        role, blocks = "user", []
        if message["role"] == "system":
            continue
        if message["role"] == "tool":
            blocks = [
                {
                    "type": "tool_result",
                    "tool_use_id": message["tool_call_id"],
                    "content": message["content"],
                    "is_error": bool(message.get("is_error")),
                }
            ]
        elif message.get("state") is not None:
            role, blocks = "assistant", message["state"]
        else:
            role = message["role"]
            if message["content"]:
                blocks = [{"type": "text", "text": message["content"]}]
            for call in message.get("tool_calls") or ():
                # The API takes only objects here.
                given = call["arguments"] if isinstance(call["arguments"], dict) else {"malformed": call["arguments"]}
                blocks.append({"type": "tool_use", "id": call["id"], "name": call["name"], "input": given})
        # The API wants the results of parallel calls together in one message.
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        elif blocks:
            out.append({"role": role, "content": list(blocks)})
    body: dict[str, Any] = {"max_tokens": 4096, "messages": out}
    if system := "\n\n".join(m["content"] for m in messages if m["role"] == "system"):
        body["system"] = system
    if tools:
        body["tools"] = [{key: t[key] for key in ("name", "description", "input_schema")} for t in tools]
    return body


def _from_anthropic(data: Any, spare: str) -> ModelResponse:
    blocks, usage, reason = data["content"], data.get("usage"), data.get("stop_reason")
    calls = tuple(
        ToolCall(b.get("id") or f"{spare}_{i}", b["name"], b["input"] if isinstance(b["input"], dict) else str(b["input"]))
        for i, b in enumerate(blocks)
        if b["type"] == "tool_use"
    )
    cached, written = _count(usage, "cache_read_input_tokens"), _count(usage, "cache_creation_input_tokens")
    fresh = _count(usage, "input_tokens")  # here without the cached ones
    return ModelResponse(
        text="".join(b["text"] for b in blocks if b["type"] == "text") or None,
        tool_calls=calls,
        usage=TokenUsage(
            None if fresh is None else fresh + (cached or 0) + (written or 0), _count(usage, "output_tokens"), cached
        ),
        model_id=data.get("model"),
        finish_reason=_ANTHROPIC_REASONS.get(reason, reason),
        # Thinking is signed, and the API wants it back as it was.
        state=blocks if any(b["type"] not in ("text", "tool_use") for b in blocks) else None,
    )
