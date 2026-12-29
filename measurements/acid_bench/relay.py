"""The only way from the benchmark to a model.

The benchmark calls models through litellm, which has its own way to each provider, so a gate around
`openai.OpenAI` would miss it. Here the gate is a small server on this machine. The process of the
benchmark gets its address and a random word instead of a key, and no key at all: whatever its
configuration says, it cannot reach a provider. This process has the key, and before each request it asks
`measurements.openrouter` if the model may be called and the ledger if the money is there.
"""

from __future__ import annotations

import copy
import json
import secrets
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

from measurements import google as google_gate
from measurements import openrouter as openrouter_gate
from measurements.openrouter import NotAllowed, read_answer, read_error
from measurements.responses_bridge import CapReached, ChatClient, Ledger, ProviderError
from plotarmor.contract import ContractError, loads
from plotarmor.models import ModelResponse, TokenUsage

OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
_FOR_ALL = {401, 402, 403, 404}  # the key, the money or the model, and never one conversation alone
_PASSING = {408, 409, 429}
Answer = tuple[int, dict[str, Any]]
Send = Callable[[dict[str, Any]], Answer]


class Relay:
    """`send` passes one chat request on and returns the status and the answer.

    `stopped` says why nothing more is sent: the cap, a model that is not allowed, or a refusal of the
    provider that every other conversation would get as well."""

    def __init__(self, send: Send) -> None:
        self.stopped: str | None = None
        self._has_worked = False
        word = self.word = secrets.token_hex(16)
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Authorization") != f"Bearer {word}" or not self.path.endswith("/chat/completions"):
                    status, answer = 403, _error("not for you")
                else:
                    try:
                        request = loads(body)
                    except ContractError:
                        request = None
                    if not isinstance(request, dict):
                        status, answer = 400, _error("expected an unambiguous JSON request")
                    else:
                        status, answer = relay._pass_on(send, request)
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1"

    def _pass_on(self, send: Send, body: dict[str, Any]) -> Answer:
        if self.stopped is None:
            try:
                status, answer = send(body)
                self._has_worked |= status == 200
                if status in _FOR_ALL or (not self._has_worked and 400 <= status < 500 and status not in _PASSING):
                    self.stopped = answer["error"]["message"]
                return status, answer
            except (CapReached, NotAllowed) as reason:
                self.stopped = str(reason)
            except Exception as error:  # noqa: BLE001 - the benchmark must get an answer, or it waits
                return 500, _error(f"the relay failed: {type(error).__name__}")
        return 402, _error(self.stopped)

    def __enter__(self) -> Relay:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def openrouter(
    model: str, fixed: Mapping[str, Any], key: str, ledger: Ledger, url: str = OPENROUTER, *,
    google: bool = False, rehearsal: bool = False,
) -> Send:
    """Sends what litellm wrote, with `fixed` on top: the provider, reasoning and the output limit."""

    gate = google_gate if google else openrouter_gate
    signatures = _GoogleCalls() if google else None
    if google and not rehearsal:
        google_gate.check(url, {"model": model, **fixed}, output_limit=ledger.output_limit)

    def send(body: dict[str, Any]) -> Answer:
        body = {**body, "model": body.get("model"), **fixed}
        if body["model"] != model:
            if google:
                raise NotAllowed("the model does not match this run")
            raise NotAllowed(f"this run is for {model}, not for {body['model']}")
        if signatures is not None:
            body = signatures.restore(body)
        data, held = gate.reserve(ledger, body)
        request = urllib.request.Request(
            url, data, {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "benchmark"}
        )
        status, answer = 502, _error("the provider gave no answer")
        try:
            with _direct.open(request, timeout=600) as response:
                status, answer = response.status, read_answer(ledger, held, response.read(), key)
        except urllib.error.HTTPError as error:
            status, answer = error.code, _error(f"the provider answered HTTP {error.code}{read_error(ledger, held, error, key)}")
        except (OSError, ValueError):
            pass
        if status == 200:
            ledger.settle(held, _usage(answer, thinking=google))
            if signatures is not None:
                answer = signatures.remember(answer)
        else:
            ledger.settle(held, None, f"HTTP {status}")
        if "choices" not in answer and status == 200:
            return 502, _error("the provider answered without a message")
        return status, answer

    return send


def responses(model: str, reasoning: Mapping[str, Any] | None, base_url: str, ledger: Ledger) -> Send:
    """For a server that speaks only the Responses API."""
    client = ChatClient(ledger, base_url)

    def send(body: dict[str, Any]) -> Answer:
        if body.get("model") != model:
            raise NotAllowed(f"this run is for {model}, not for {body.get('model')}")
        try:
            answer = client.create(
                model=model,
                messages=[{"content": None, **message} for message in body["messages"]],
                tools=body.get("tools") or (),
                extra_body={"reasoning": dict(reasoning)} if reasoning else None,
            )
        except ProviderError as error:
            return error.status_code or 502, _error(str(error))
        choice = _plain(answer.choices[0])
        if choice["finish_reason"] == "refusal":
            choice["finish_reason"] = "stop"  # litellm knows no refusal. The text says it
        choice = {"index": 0, **choice}
        usage = _plain(answer.usage)
        usage["total_tokens"] = (usage["prompt_tokens"] or 0) + (usage["completion_tokens"] or 0)
        return 200, {
            "id": f"relay-{secrets.token_hex(8)}",
            "object": "chat.completion",
            "created": 0,
            "model": answer.model or model,
            "choices": [choice],
            "usage": usage,
        }

    return send


class _GoogleCalls:
    """Use relay-owned IDs because provider IDs do not identify concurrent conversations."""

    def __init__(self) -> None:
        self._calls: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def remember(self, answer: dict[str, Any]) -> dict[str, Any]:
        answer = copy.deepcopy(answer)
        choices = answer.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise CapReached("Google did not return one completion")
        with self._lock:
            for call in (choices[0].get("message") or {}).get("tool_calls") or ():  # Google may send null
                alias = f"relay-{secrets.token_hex(16)}"
                self._calls[alias] = copy.deepcopy(call)
                call["id"] = alias
                call.pop("extra_content", None)
        return answer

    def restore(self, body: dict[str, Any]) -> dict[str, Any]:
        body = copy.deepcopy(body)
        with self._lock:
            for message in body.get("messages", ()):
                for call in message.get("tool_calls") or ():
                    saved = self._calls.get(call.get("id"))
                    if saved is None or not _same_function(call.get("function"), saved.get("function")):
                        raise CapReached("Google tool call identity is unknown or changed")
                    call.clear()
                    call.update(copy.deepcopy(saved))
                if message.get("role") == "tool":
                    saved = self._calls.get(message.get("tool_call_id"))
                    if saved is None:
                        raise CapReached("Google tool result identity is unknown")
                    message["tool_call_id"] = saved.get("id", "")
        return body


def _same_function(left: Any, right: Any) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict) or left.get("name") != right.get("name"):
        return False
    try:
        return json.dumps(loads(left["arguments"]), sort_keys=True) == json.dumps(loads(right["arguments"]), sort_keys=True)
    except (ContractError, KeyError, TypeError):
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the key would go with it


_direct = urllib.request.build_opener(_NoRedirect)


def _usage(answer: Mapping[str, Any], *, thinking: bool = False) -> ModelResponse | None:
    usage = answer.get("usage")
    if not isinstance(usage, dict):
        return None
    inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
    reasoning = None
    if thinking:
        total = usage.get("total_tokens")
        if any(type(value) is not int or value < 0 for value in (inputs, outputs, total)):
            return None
        if total < inputs or outputs > total - inputs:
            return None
        reasoning = total - inputs - outputs
        outputs = max(outputs, total - inputs)
    return ModelResponse(usage=TokenUsage(inputs, outputs, reasoning_tokens=reasoning))


def _plain(value: Any) -> Any:
    if isinstance(value, SimpleNamespace):
        return {name: _plain(item) for name, item in vars(value).items()}
    return [_plain(item) for item in value] if isinstance(value, list) else value


def _error(message: str) -> dict[str, Any]:
    return {"error": {"message": message}}
