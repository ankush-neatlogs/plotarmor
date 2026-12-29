"""Live models: OpenAI-compatible chat completions, OpenAI responses and Anthropic messages."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .client import Message, ModelError, ModelResponse, TokenUsage, ToolCall, ToolSchema
from .fields import arguments, count, text
from .keys import contains_key_in_answer, without_key
from .responses import MAX_ANSWER, StreamFailed, from_responses, read_stream, to_responses

_DEFAULTS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "responses": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
}
_PATHS = {"openai": "/chat/completions", "responses": "/responses", "anthropic": "/messages"}
_SET_BY_CLIENT = {"model", "messages", "tools", "system", "stream", "input", "instructions", "store"}
_RETRY_STATUS = {408, 409, 429}  # and every 5xx
_MAX_WAIT_S = 30.0


@dataclass(frozen=True, slots=True)
class ModelSettings:
    """`key_env` names the environment variable that holds the key. An empty name sends no key, for
    a local server. `timeout_s` is the longest silence, which a keep-alive ends too, and `total_s`
    the longest time for one whole attempt. `options` goes into the
    request as it is, such as {"max_tokens": 1000}, and into a recording, so never put a secret there.

    `limits_output` says if the server keeps to an output limit. Not every server with this API does, so None means no
    for `responses` and yes for the others. Without it, a cost can only be capped at the most that
    the model may ever write.
    """

    api: Literal["openai", "responses", "anthropic"]
    model: str
    base_url: str | None = None
    key_env: str | None = None
    timeout_s: float = 60.0
    retries: int = 2
    options: Mapping[str, Any] = field(default_factory=dict)
    total_s: float = 600.0
    limits_output: bool | None = None

    def __post_init__(self) -> None:
        if self.api not in _DEFAULTS:
            raise ValueError(f"api is {self.api!r}. Use one of: {', '.join(_DEFAULTS)}.")
        if not self.model:
            raise ValueError("model is empty. Name the model to use.")
        if self.timeout_s <= 0 or self.total_s <= 0 or self.retries < 0:
            raise ValueError("timeout_s and total_s must be over 0, and retries 0 or more.")
        if taken := _SET_BY_CLIENT & set(self.options):
            raise ValueError(f"options may not hold {', '.join(sorted(taken))}: the client sets it.")
        if self.api == "responses" and "max_tokens" in self.options:
            raise ValueError("The responses API calls its output limit max_output_tokens, not max_tokens.")
        url = urllib.parse.urlsplit(self.base_url or "https://default")
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and local)):
            raise ValueError("base_url must start with https://, or http:// for this machine only.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the key on to wherever the redirect points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class _Deadline:
    """Ends an exchange when its time is up, whatever it is doing: a server that sends a byte now and
    then never lets a read time out. Connecting has only the timeout of the socket."""

    def __init__(self, seconds: float) -> None:
        self.passed = False
        self._connection: http.client.HTTPConnection | None = None
        self._socket: socket.socket | None = None
        self._timer = threading.Timer(seconds, self._end)
        self._timer.daemon = True

    def __enter__(self) -> _Deadline:
        self._timer.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._timer.cancel()

    def _end(self) -> None:
        self.passed = True
        # Until it is connected, the connection has the socket. Later it forgets it, and only we know.
        if open_socket := self._socket or (self._connection and self._connection.sock):
            try:
                socket.socket.shutdown(open_socket, socket.SHUT_RDWR)  # wakes the thread that reads
            except OSError:
                pass

    def watch(self, connection: http.client.HTTPConnection) -> http.client.HTTPConnection:
        connect = connection.connect

        def connect_and_tell() -> None:
            connect()
            self._socket = connection.sock
            if self.passed:
                raise TimeoutError

        self._connection = connection
        connection.connect = connect_and_tell  # type: ignore[method-assign]
        return connection


class _Request(urllib.request.Request):
    deadline: _Deadline


class _Http(urllib.request.HTTPHandler):
    def http_open(self, req: Any) -> Any:
        return self.do_open(lambda *a, **k: req.deadline.watch(http.client.HTTPConnection(*a, **k)), req)


class _Https(urllib.request.HTTPSHandler):
    def https_open(self, req: Any) -> Any:
        return self.do_open(lambda *a, **k: req.deadline.watch(http.client.HTTPSConnection(*a, **k)), req)


class HttpModel:
    """Calls the provider. Tries again after a timeout, a lost connection, a stream that was cut and
    the statuses 408, 409, 429 and 5xx, and raises ModelError for the last failure. An attempt that
    failed may still be billed, and its usage is not known.

    `key_came_back` becomes true when the provider has sent the whole key, in an answer or an error. It is
    taken out of both, and the caller decides if it still trusts such a provider."""

    def __init__(self, settings: ModelSettings) -> None:
        self.settings = settings
        self.key_came_back = False
        base_url, key_env = _DEFAULTS[settings.api]
        self._url = (settings.base_url or base_url).rstrip("/") + _PATHS[settings.api]
        self._key_env = key_env if settings.key_env is None else settings.key_env
        handlers: list[Any] = [_NoRedirect, _Http, _Https]
        if urllib.parse.urlsplit(self._url).scheme == "http":
            # A proxy would read the key of a plain request. For https it only sees a tunnel.
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    @property
    def about(self) -> Mapping[str, Any]:
        about = {"api": self.settings.api, "model": self.settings.model, "options": dict(self.settings.options)}
        return about if self.limits_output else {**about, "limits_output": False}

    @property
    def limits_output(self) -> bool:
        """False: the server may write more than the limit in `options` allows."""
        said = self.settings.limits_output
        return self.settings.api != "responses" if said is None else said

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSchema] = ()) -> ModelResponse:
        ask, understand = _FORMS[self.settings.api]
        body = {
            "model": self.settings.model,
            **ask(messages, tools),
            **self.settings.options,
        }
        key = self._key()
        data, failed = self._post(json.dumps(body).encode(), key)
        self._look_for(key, data)
        try:
            # A server that leaves out the id of a call gets one that no other turn has.
            spare = f"call_{len(messages)}"
            response, found = _hide_in_response(key, understand(data, spare))
            self.key_came_back = self.key_came_back or found
            return replace(response, failed_attempts=failed)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            pass
        raise ModelError("bad_response", f"The answer of the provider does not have the form of the {self.settings.api} API.")

    def _look_for(self, key: str, answer: Any) -> None:
        self.key_came_back = self.key_came_back or contains_key_in_answer(key, answer)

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

    def _post(self, body: bytes, key: str) -> tuple[Any, int]:
        """The answer, and how many attempts failed before it."""
        headers = {"Content-Type": "application/json", "User-Agent": "plotarmor"}
        if self.settings.api == "responses":
            headers["Accept"] = "text/event-stream"
        if self.settings.api == "anthropic":
            headers["anthropic-version"] = "2023-06-01"
        if key and self.settings.api == "anthropic":
            headers["x-api-key"] = key
        elif key:
            headers["Authorization"] = f"Bearer {key}"
        request = _Request(self._url, body, headers)
        attempt = 0
        while True:
            answer, wait = self._attempt(request, key)
            if not isinstance(answer, ModelError):
                return answer, attempt
            if wait is None or attempt == self.settings.retries:
                raise answer
            time.sleep(min(max(wait, 0.5 * 2**attempt), _MAX_WAIT_S))
            attempt += 1

    def _attempt(self, request: _Request, key: str) -> tuple[Any, float | None]:
        """The parsed answer, or an error with the least seconds to wait, None if trying again is no use."""
        total = self.settings.total_s
        with _Deadline(total) as deadline:
            request.deadline = deadline
            answer, wait = self._exchange(request, key)
        if isinstance(answer, ModelError) and deadline.passed:
            return ModelError("timeout", f"The answer of the provider took more than {total:g} seconds."), 0.0
        return answer, wait

    def _exchange(self, request: _Request, key: str) -> tuple[Any, float | None]:
        seconds = self.settings.timeout_s
        begun = False
        try:
            with self._opener.open(request, timeout=seconds) as response:
                begun = True
                if self.settings.api == "responses":
                    return read_stream(response, seconds), None
                body = response.read(MAX_ANSWER + 1)
                # read() with a limit does not complain about a missing end.
                cut = bool(response.length)
        except StreamFailed as failure:
            self._look_for(key, str(failure))
            return ModelError(failure.kind, _hide(key, str(failure))[:600]), 0.0 if failure.again else None
        except urllib.error.HTTPError as error:
            with error:
                said = _body(error)
            self._look_for(key, said)
            return _http_error(error, said, key)
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
                return ModelError("timeout", f"The provider sent nothing for {seconds:g} seconds."), 0.0
            if begun:
                return _cut_off(), 0.0
            return ModelError("network", f"The connection to the provider failed ({type(error).__name__})."), 0.0
        self._look_for(key, body)
        if len(body) > MAX_ANSWER:
            return ModelError("bad_response", "The answer of the provider is far too long."), None
        try:
            if not cut:
                data = json.loads(body)
                found = _failure_in_the_body(data) if self.settings.api == "openai" else None
                if found is None:
                    return data, None
                return ModelError(found[0].kind, _hide(key, str(found[0])), found[0].status), found[1]
        except ValueError:
            if not _breaks_off(body):
                return ModelError("bad_response", "The answer of the provider is not JSON."), None
        return _cut_off(), 0.0


def _cut_off() -> ModelError:
    return ModelError("provider_failed", "The provider cut the answer off before it was complete.")


def _breaks_off(body: bytes) -> bool:
    """Is this the beginning of a JSON text? A server between us and the model may pass on half an
    answer as if it were whole."""
    text = body.decode(errors="replace").strip()
    if not text.startswith(("{", "[")):
        return not text
    marks = re.sub(r'"(?:[^"\\]|\\.)*(?:"|\\?\Z)', "", text, flags=re.DOTALL)
    return marks.count("{") + marks.count("[") > marks.count("}") + marks.count("]")


def _hide(key: str, value: Any) -> Any:
    """The value without the key in any of its texts. A provider should never send it back, but some do."""
    return without_key(key, value)[0]


def _hide_in_response(key: str, response: ModelResponse) -> tuple[ModelResponse, bool]:
    found = False

    def hide(value: Any) -> Any:
        nonlocal found
        value, seen = without_key(key, value)
        found = found or seen
        return value

    return (
        replace(
            response,
            text=hide(response.text),
            tool_calls=tuple(ToolCall(hide(c.id), hide(c.name), hide(c.arguments)) for c in response.tool_calls),
            model_id=hide(response.model_id),
            finish_reason=hide(response.finish_reason),
            state=hide(response.state),
            provider=hide(response.provider),
        ),
        found,
    )


def _body(error: urllib.error.HTTPError) -> bytes:
    try:
        return error.read(1 << 20)
    except (OSError, http.client.HTTPException):
        return b""


def _http_error(error: urllib.error.HTTPError, body: bytes, key: str) -> tuple[ModelError, float | None]:
    status = error.code
    if status in (401, 403):
        # Providers quote parts of the key in these messages, so theirs is not passed on.
        return ModelError("auth", f"The provider refused the key (HTTP {status}). Check the key and its access.", status), None
    detail = ""
    try:
        said = json.loads(body)["error"]
        said = said["message"] if isinstance(said, dict) else said
        detail = ": " + _hide(key, str(said))[:500]
    except (ValueError, KeyError, TypeError):
        pass
    kind = "rate_limit" if status == 429 else "provider_failed" if status >= 500 else "http"
    failure = ModelError(kind, f"The provider answered HTTP {status}{detail}", status)
    if status not in _RETRY_STATUS and status < 500:
        return failure, None
    wait = error.headers.get("Retry-After", "")
    return failure, float(wait) if wait.isascii() and wait.isdigit() else 0.0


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
            # A provider that sends its reasoning in parts wants them back as they were, before the results.
            state = message.get("state")
            kept = {"reasoning_details": state["reasoning_details"]} if isinstance(state, dict) and "reasoning_details" in state else {}
            out.append({"role": "assistant", "content": message["content"], **kept, "tool_calls": sent})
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


def _failure_in_the_body(data: Any) -> tuple[ModelError, float | None] | None:
    """An answer with status 200 that is no answer: an error in the body, or nothing at all.

    A server that stands for several providers reports a provider's failure this way, and an answer
    without text and without a call when a provider is still starting up. Both may be billed.
    """
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    error = data.get("error") if not choices else choice.get("error")
    if error:
        code = error.get("code") if isinstance(error, dict) else None
        said = str(error.get("message") if isinstance(error, dict) else error)[:500]
        status = code if type(code) is int else None
        kind = "rate_limit" if status == 429 else "provider_failed"
        again = status is None or status in _RETRY_STATUS or status >= 500
        return ModelError(kind, f"The provider answered with an error in the body: {said}", status), 0.0 if again else None
    message = choice.get("message") if choice else None
    if isinstance(message, dict) and choice.get("finish_reason") not in ("length", "content_filter"):
        if not message.get("content") and not message.get("tool_calls") and not message.get("refusal"):
            return ModelError("provider_failed", "The provider answered with no text and no tool call."), 0.0
    return None


def _from_openai(data: Any, spare: str) -> ModelResponse:
    choice = data["choices"][0]
    message, usage = choice["message"], data.get("usage")
    cost = usage.get("cost") if isinstance(usage, dict) else None
    details = message.get("reasoning_details")
    calls = tuple(
        ToolCall(call.get("id") or f"{spare}_{i}", call["function"]["name"], arguments(call["function"]["arguments"]))
        for i, call in enumerate(message.get("tool_calls") or ())
    )
    refusal, reason = text(message.get("refusal")), choice.get("finish_reason")
    return ModelResponse(
        text=refusal or text(message.get("content")),
        tool_calls=calls,
        usage=TokenUsage(
            count(usage, "prompt_tokens"),
            count(usage, "completion_tokens"),
            count(usage, "prompt_tokens_details", "cached_tokens"),
            count(usage, "completion_tokens_details", "reasoning_tokens"),
            # In dollars. A whole microdollar more, so that a cost is never counted too low.
            math.ceil(cost * 1_000_000) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < 1e9 else None,
        ),
        model_id=data.get("model"),
        finish_reason="refusal" if refusal or reason == "content_filter" else reason,
        state={"reasoning_details": details} if isinstance(details, list) and details else None,
        provider=text(data.get("provider")),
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
    cached, written = count(usage, "cache_read_input_tokens"), count(usage, "cache_creation_input_tokens")
    fresh = count(usage, "input_tokens")  # here without the cached ones
    return ModelResponse(
        text="".join(b["text"] for b in blocks if b["type"] == "text") or None,
        tool_calls=calls,
        usage=TokenUsage(
            None if fresh is None else fresh + (cached or 0) + (written or 0), count(usage, "output_tokens"), cached
        ),
        model_id=data.get("model"),
        finish_reason=_ANTHROPIC_REASONS.get(reason, reason),
        # Thinking is signed, and the API wants it back as it was.
        state=blocks if any(b["type"] not in ("text", "tool_use") for b in blocks) else None,
    )


_FORMS = {
    "openai": (_to_openai, _from_openai),
    "responses": (to_responses, from_responses),
    "anthropic": (_to_anthropic, _from_anthropic),
}
