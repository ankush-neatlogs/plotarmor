"""The OpenAI Responses API, always as a stream and with nothing stored at the provider.

The forms follow the public API reference and the types of OpenAI's own Python library. An answer
counts only when the stream says that it is complete. Before that, everything is thrown away.
"""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from plotarmor.contract import loads

from .client import Message, ModelResponse, TokenUsage, ToolCall, ToolSchema
from .fields import arguments, count, text

MAX_LINE = 8 << 20  # bytes. An answer of a model is far below both
MAX_ANSWER = 64 << 20
# Stopped early on purpose. Any other reason is a failure, or half an answer would pass for a whole one.
_INCOMPLETE = {"max_output_tokens": "length", "content_filter": "refusal"}
_WORTH_ANOTHER_TRY = {None, "server_error", "rate_limit_exceeded"}


class StreamFailed(Exception):
    """No whole answer came. The text may quote the provider, so the caller takes the key out."""

    def __init__(self, kind: str, message: str, *, again: bool) -> None:
        super().__init__(message)
        self.kind, self.again = kind, again


# --- The request -----------------------------------------------------------------------------------


def to_responses(messages: Sequence[Message], tools: Sequence[ToolSchema]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for message in messages:
        role = message["role"]
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": message["content"]})
        elif role == "user":
            items.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": message["content"]}]})
        elif role == "assistant" and message.get("state") is not None:
            items.extend(message["state"])
        elif role == "assistant":
            if message["content"]:
                items.append(_said(message["content"]))
            items.extend(_called(call["id"], call["name"], call["arguments"]) for call in message.get("tool_calls") or ())
    body: dict[str, Any] = {
        "input": items,
        "stream": True,
        "store": False,
        # With nothing stored, the model can only go on thinking if it gets its reasoning back.
        "include": ["reasoning.encrypted_content"],
    }
    if system := "\n\n".join(m["content"] for m in messages if m["role"] == "system"):
        body["instructions"] = system
    if tools:
        # Without `strict` this API rewrites the schemas and makes optional arguments required.
        body["tools"] = [
            {
                "type": "function",
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
                "strict": False,
            }
            for t in tools
        ]
    return body


def _said(content: str) -> dict[str, Any]:
    return {"type": "message", "role": "assistant", "content": content}


def _refused(item: Mapping[str, Any]) -> dict[str, Any]:
    """A refusal goes back as the output message that it was: the short form has no place for it."""
    kept = {key: item[key] for key in ("type", "id", "role", "status", "phase") if item.get(key)}
    parts = [
        {"type": "refusal", "refusal": part["refusal"]}
        if part["type"] == "refusal"
        else {"type": "output_text", "text": part["text"], "annotations": []}
        for part in item["content"]
        if part["type"] in ("refusal", "output_text")
    ]
    return {**kept, "content": parts}


def _called(call_id: str, name: str, given: Any) -> dict[str, Any]:
    given = given if isinstance(given, str) else json.dumps(given)
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": given}


# --- The stream ------------------------------------------------------------------------------------


def read_stream(stream: http.client.HTTPResponse, timeout_s: float) -> dict[str, Any]:
    """The finished response object, with all of its `output`. Raises StreamFailed for anything else."""
    done: dict[int, Any] = {}
    begun: set[int] = set()
    try:
        for event in _events(stream):
            kind = event.get("type")
            if kind == "response.output_item.added":
                begun.add(event["output_index"])
            elif kind == "response.output_item.done":
                done[event["output_index"]] = event["item"]
            elif kind == "error" or (kind is None and event.get("error")):
                # The reference has the fields in the event itself, and some servers in `error`.
                raise _failure(event.get("error") or event)
            elif kind == "response.failed":
                failed = event.get("response")
                raise _failure(failed.get("error") if isinstance(failed, dict) else None)
            elif kind in ("response.completed", "response.incomplete"):
                response = event["response"]
                if not isinstance(response, dict):
                    raise TypeError("response must be a JSON object")
                # The last event may leave the items out. The reference says to use those that were done.
                if len(done) >= len(response.get("output") or ()):
                    response["output"] = [done[index] for index in sorted(done)]
                complete = kind == "response.completed"
                response["status"] = "completed" if complete else "incomplete"
                if complete and (
                    len(response["output"]) < len(begun)
                    or any(item.get("status") in ("in_progress", "incomplete") for item in response["output"])
                ):
                    raise StreamFailed("provider_failed", "The provider ended its answer with a part of it missing.", again=True)
                if not complete and (why := (response.get("incomplete_details") or {}).get("reason")) not in _INCOMPLETE:
                    raise StreamFailed("provider_failed", f"The provider stopped its answer early (reason: {why}).", again=True)
                return response
    except TimeoutError:
        raise StreamFailed("timeout", f"The provider sent nothing for {timeout_s:g} seconds.", again=True) from None
    except (OSError, http.client.HTTPException, ValueError):
        pass  # the connection broke, or an event did and is no JSON: the same as an early end
    except (KeyError, TypeError, AttributeError):
        raise StreamFailed("bad_response", "The provider sent an event that does not have the form of the responses API.", again=False) from None
    raise StreamFailed("provider_failed", "The provider cut the answer off before it was complete.", again=True)


def _events(stream: http.client.HTTPResponse) -> Iterator[dict[str, Any]]:
    """Server-sent events. Lines are read as bytes, so a character may arrive in pieces. An event
    without the empty line after it was cut off, and does not count."""
    data: list[bytes] = []
    size = 0
    while line := stream.readline(MAX_LINE + 1):
        size += len(line)
        if len(line) > MAX_LINE or size > MAX_ANSWER:
            raise StreamFailed("bad_response", "The answer of the provider is far too long.", again=False)
        if not line.endswith(b"\n"):
            return
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            data.append(line[5:].removeprefix(b" "))
        elif not line and data:
            whole, data = b"\n".join(data), []
            if whole == b"[DONE]":
                return
            event = loads(whole)
            if not isinstance(event, dict):
                raise TypeError("an event is an object")
            yield event


def _failure(error: Any) -> StreamFailed:
    error = error if isinstance(error, dict) else {}
    code, said = error.get("code"), error.get("message")
    detail = " ".join(str(part) for part in (code and f"({code})", said) if part)
    return StreamFailed(
        "rate_limit" if code == "rate_limit_exceeded" else "provider_failed",
        f"The provider failed during its answer{': ' + detail if detail else '.'}",
        again=code in _WORTH_ANOTHER_TRY,
    )


# --- The answer ------------------------------------------------------------------------------------


def from_responses(data: Mapping[str, Any], spare: str) -> ModelResponse:
    said: list[str] = []
    refused: list[str] = []
    calls: list[ToolCall] = []
    state: list[dict[str, Any]] = []
    needed = False
    for i, item in enumerate(data["output"]):
        if item["type"] == "message":
            words = "".join(part["text"] for part in item["content"] if part["type"] == "output_text")
            refusals = [part["refusal"] for part in item["content"] if part["type"] == "refusal"]
            said.append(words)
            refused += refusals
            if refusals:
                needed = True
                state.append(_refused(item))
            elif words:
                state.append(_said(words))
                if item.get("phase"):
                    needed = True
                    state[-1]["phase"] = item["phase"]
        elif item["type"] == "function_call":
            call = ToolCall(item.get("call_id") or f"{spare}_{i}", item["name"], arguments(item["arguments"]))
            calls.append(call)
            # Without its own id, which would point to something that the provider did not store.
            state.append(_called(call.id, call.name, item["arguments"]))
        elif item["type"] == "reasoning" and item.get("encrypted_content"):
            # The readable summary is not needed, and the API wants the field all the same.
            needed = True
            kept = {key: item[key] for key in ("type", "id", "encrypted_content") if key in item}
            state.append({**kept, "summary": []})
    reason = "tool_calls" if calls else "stop"
    if data["status"] == "incomplete":
        reason = _INCOMPLETE[data["incomplete_details"]["reason"]]
        # The arguments may be cut off, also when they happen to be valid JSON.
        calls, state = [], []
    usage = data.get("usage")
    return ModelResponse(
        text=text("".join(refused) or "".join(said)),
        tool_calls=tuple(calls),
        usage=TokenUsage(
            count(usage, "input_tokens"),
            count(usage, "output_tokens"),
            count(usage, "input_tokens_details", "cached_tokens"),
            count(usage, "output_tokens_details", "reasoning_tokens"),
        ),
        model_id=data.get("model"),
        finish_reason="refusal" if refused else reason,
        state=state if needed and state else None,
    )
