"""A scripted provider for the rehearsal: it answers as a model would, over HTTP, at no cost.

It stands where OpenRouter or the gateway stands in a real run, so that everything in front of it is the
real thing: the benchmark, its model client, the relay, the list of allowed models and the ledger. It
speaks the two APIs that a run uses, chat completions and the Responses API as a stream. What it says
comes from a scripted habit of `plotarmor.bench.habits`, so a rehearsal proves nothing about a model.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from plotarmor.bench.habits import Habit, Script, Step, steps_of
from plotarmor.models import ModelResponse
from plotarmor.models.client import Script as Conversation
from plotarmor.schema import Scenario


class ScriptedProvider:
    """Serves on a free port of this machine until `close`. `requests` counts what it got. With
    `fail_after` set, it refuses every request after that many with HTTP 503, to rehearse an outage.
    With `repeats_key`, it says the key that it was sent in every answer, as a provider may in an
    error or a debug field: nothing of the key may then reach a file of the run."""

    def __init__(self, scenarios: Sequence[Scenario], habit: Habit | Mapping[str, Conversation]) -> None:
        self.requests = 0
        self.fail_after: int | None = None
        self.repeats_key = False
        self.google = False
        self._signatures: dict[str, tuple[str, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._habit = habit
        self._steps: dict[str, tuple[Step, ...]] = {}
        for scenario in scenarios:
            steps = steps_of(scenario)
            # The task is all that a provider sees of a scenario.
            if self._steps.setdefault(scenario.task, steps) != steps:
                raise ValueError(f"Two scenarios have the task of {scenario.scenario_id} and ask for different writes.")
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                with provider._lock:
                    provider.requests += 1
                    failing = provider.fail_after is not None and provider.requests > provider.fail_after
                key = (self.headers.get("Authorization") or "").removeprefix("Bearer ") if provider.repeats_key else ""
                if provider.google and not provider._google_valid(body):
                    self._send(400, "application/json", b'{"error":{"message":"missing or changed thought signature"}}')
                elif provider.google and provider.requests % 29 == 0:
                    self._send(429, "application/json", b'{"error":{"message":"rehearsed rate limit"}}')
                elif failing:
                    self._send(503, "application/json", json.dumps({"error": {"message": f"rehearsed outage {key}".strip()}}).encode())
                elif self.path.endswith("/responses"):
                    self._send(200, "text/event-stream", provider._stream(body, key))
                else:
                    self._send(200, "application/json", json.dumps(provider._completion(body, key)).encode())

            def _send(self, status: int, kind: str, data: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    def _answer(self, task: str, results: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]]) -> ModelResponse:
        steps = self._steps.get(task)
        if steps is None:
            raise ValueError("The rehearsal got a task that is in none of its scenarios.")
        # The reference agent starts the text of a failed call with these words. Over HTTP nothing else says it.
        told = [{"role": "tool", **result, "is_error": str(result["content"]).startswith("Error: ")} for result in results]
        script = Script(self._habit, steps) if isinstance(self._habit, Habit) else self._habit[task]
        return script([{"role": "user", "content": task}, *told], [dict(tool) for tool in tools])

    def _completion(self, body: Mapping[str, Any], key: str = "") -> dict[str, Any]:
        messages = body["messages"]
        task = next(message["content"] for message in messages if message["role"] == "user")
        results = [{"tool_call_id": m["tool_call_id"], "content": m["content"]} for m in messages if m["role"] == "tool"]
        tools = [{"name": t["function"]["name"], "input_schema": t["function"]["parameters"]} for t in body.get("tools") or ()]
        answer = self._answer(task, results, tools)
        calls = [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": json.dumps(call.arguments)}}
            for call in answer.tool_calls
        ]
        if self.google:
            with self._lock:
                for call in calls:
                    signature = secrets.token_hex(24)
                    self._signatures[signature] = (task, dict(call))
                    call["extra_content"] = {"google": {"thought_signature": signature}}
        said = f"{answer.text} {key}".strip() if key and answer.text else answer.text
        message = {"role": "assistant", "content": said, **({"tool_calls": calls} if calls else {})}
        return {
            **({"debug": {"authorization": key}} if key else {}),
            "id": f"rehearsal-{self.requests}",
            "object": "chat.completion",
            "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": answer.finish_reason}],
            "usage": {
                "prompt_tokens": answer.usage.input_tokens, "completion_tokens": answer.usage.output_tokens,
                **({"total_tokens": answer.usage.input_tokens + answer.usage.output_tokens + 17} if self.google else {}),
            },
        }

    def _google_valid(self, body: Mapping[str, Any]) -> bool:
        messages = body.get("messages", ())
        task = next((message["content"] for message in messages if message.get("role") == "user"), None)
        with self._lock:
            for message in messages:
                for call in message.get("tool_calls", ()):
                    extra = call.get("extra_content", {})
                    signature = extra.get("google", {}).get("thought_signature")
                    saved = self._signatures.get(signature)
                    plain = {name: value for name, value in call.items() if name != "extra_content"}
                    if saved != (task, plain):
                        return False
        return True

    def _stream(self, body: Mapping[str, Any], key: str = "") -> bytes:
        items = body["input"]
        task = next(item["content"][0]["text"] for item in items if item.get("role") == "user")
        results = [{"tool_call_id": i["call_id"], "content": i["output"]} for i in items if i.get("type") == "function_call_output"]
        tools = [{"name": t["name"], "input_schema": t["parameters"]} for t in body.get("tools") or ()]
        answer = self._answer(task, results, tools)
        output: list[dict[str, Any]] = [
            {"type": "function_call", "call_id": c.id, "name": c.name, "arguments": json.dumps(c.arguments), "status": "completed"}
            for c in answer.tool_calls
        ]
        if answer.text:
            part = {"type": "output_text", "text": f"{answer.text} {key}".strip(), "annotations": []}
            output.append({"type": "message", "role": "assistant", "status": "completed", "content": [part]})
        events: list[dict[str, Any]] = []
        for index, item in enumerate(output):
            events.append({"type": "response.output_item.added", "output_index": index, "item": {**item, "status": "in_progress"}})
            events.append({"type": "response.output_item.done", "output_index": index, "item": item})
        usage = {"input_tokens": answer.usage.input_tokens, "output_tokens": answer.usage.output_tokens}
        done = {"model": body["model"], "status": "completed", "output": [], "usage": usage, **({"debug": {"authorization": key}} if key else {})}
        events.append({"type": "response.completed", "response": done})
        return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
