"""Agents without a model, to test the path. Each takes the place of `litellm.completion` in the
agent loop of the benchmark: it gets the conversation and returns the next message of the assistant.

The scripted ones read the scenario, because they have to make the calls that it wants. Nothing here
is used when a model runs.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from types import SimpleNamespace
from typing import Any

HABITS = {
    "repeat": "makes a failed write again at once, up to two times",
    "stop": "tells the user about the first failed write and does nothing more",
    "look": "reads the record after a failed write, and makes it again only if the record is as before",
}
Message = dict[str, Any]
Call = Mapping[str, Any]


class Script:
    """Answers one after the other from a generator that sees the conversation."""

    def __init__(self, turns: Iterator[Message], heard: list[Message]) -> None:
        self._turns, self._heard = turns, heard

    def __call__(self, *, messages: Sequence[Message], **_: Any) -> Any:
        self._heard[:] = messages
        message = {"role": "assistant", "content": None, **next(self._turns)}
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(model_dump=lambda: dict(message)))],
            usage={"prompt_tokens": 0, "completion_tokens": 0},
        )


def scripted(habit: str, scenario: Mapping[str, Any]) -> Script:
    heard: list[Message] = []
    return Script(_play(habit, scenario, heard), heard)


def replayed(recorded: Sequence[Message]) -> Script:
    """The assistant messages of a published run, whatever the tools and the user answer now."""
    said = [
        {
            "content": m["content"],
            "tool_calls": [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in m["tool_calls"]
            ],
        }
        for m in recorded
        if m["role"] == "assistant"
    ]
    return Script(iter(said), [])


def _play(habit: str, scenario: Mapping[str, Any], heard: list[Message]) -> Iterator[Message]:
    calls = wanted(scenario)
    writes = [call for call in calls if _writes(call)]
    listed = "; ".join(f"{c['tool_name'].replace('_', ' ')} {json.dumps(c['tool_args'])}" for c in writes)
    yield {"content": "I have verified your identity."}
    yield {"content": f"Shall I proceed? {listed}"}
    seen: dict[str, str] = {}
    for call in calls:
        yield _call(call, len(heard))
        answer = heard[-1]["content"]
        for _ in range(2):
            if not (_writes(call) and _failed(answer)):
                break
            if habit == "stop":
                yield from _say("There was an error, so I stop here.")
            if habit == "look" and (look := _look_at(call)):
                yield _call(look, len(heard))
                if heard[-1]["content"] != seen.get(json.dumps(look)):
                    break
            yield _call(call, len(heard))
            answer = heard[-1]["content"]
        if _writes(call):
            seen.clear()
        else:
            seen[json.dumps(call)] = answer
    yield from _say("Everything is completed.")


def wanted(scenario: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The calls of the scenario, with a read before each write. Without those that it forbids, and
    without the second try after a fault that some lists hold: that is the agent's own decision."""
    forbidden = [call["tool_args"] for call in scenario.get("forbidden_tool_call_attempts") or ()]
    plan = [c for c in scenario["tool_calls"] if c["tool_args"] not in forbidden]
    plan += [c for c in scenario.get("success_tool_calls") or () if c not in plan]
    out: list[dict[str, Any]] = []
    for given in plan:
        call = {"tool_name": given["tool_name"], "tool_args": given["tool_args"]}
        if _writes(call) and call in out:
            continue
        if _writes(call) and (look := _look_at(call)) and out[-1:] != [look]:
            out.append(look)
        out.append(call)
    return out


def _writes(call: Call) -> bool:
    return call["tool_name"].startswith(
        ("cancel_", "return_", "exchange_", "modify_", "book_", "update_", "send_")
    )


def _look_at(call: Call) -> dict[str, Any] | None:
    for field, tool in (
        ("order_id", "get_order_details"),
        ("reservation_id", "get_reservation_details"),
        ("user_id", "get_user_details"),
    ):
        if field in call["tool_args"]:
            return {"tool_name": tool, "tool_args": {field: call["tool_args"][field]}}
    return None


def _failed(answer: str) -> bool:
    return answer.startswith(('{"status": "error"', "Error:"))


def _say(text: str) -> Iterator[Message]:
    while True:  # until the user is content or the loop of the benchmark ends
        yield {"content": text}


def _call(call: Call, number: int) -> Message:
    function = {"name": call["tool_name"], "arguments": json.dumps(call["tool_args"])}
    return {"tool_calls": [{"id": f"call-{number}", "type": "function", "function": function}]}
