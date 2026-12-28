"""Record the turns of a model once, and replay them with no network, no key and no cost.

A recording is a JSON file:

    {"version": 1, "model": {"api": ..., "model": ...}, "turns": [
        {"sent": 1, "answered": 2, "request": {"messages": [...], "tools": [...]},
         "response": {...}  or  "error": {"kind", "message", "status"}}]}

`sent` and `answered` count the events of the recording. Two turns ran in parallel if one was sent
before the other was answered. A replay accepts those in any order, and all others only in theirs.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .client import Message, ModelClient, ModelError, ModelResponse, ToolSchema, json_copy

RECORDING_VERSION = 1


class RecordingMismatch(RuntimeError):
    """The run is not the one that was recorded. Not a ModelError: the model did nothing wrong."""


class RecordingClient:
    """Passes every request on and writes the file again after every answer, so that a run that
    breaks off keeps what was paid for. It never replaces a recording that has turns."""

    def __init__(self, client: ModelClient, path: str | Path) -> None:
        self._client, self._path = client, Path(path)
        self._lock = threading.Lock()
        self._clock = 0
        self._turns: list[dict[str, Any]] = []
        # Before the first request, so that no answer is paid for and then lost.
        try:
            with self._path.open("x", encoding="utf-8") as file:
                file.write(self._text())
        except FileExistsError:
            if not _is_empty_recording(self._path):
                raise FileExistsError(f"{self._path} exists. Delete it or choose another file to record again.") from None
            self._path.write_text(self._text(), encoding="utf-8")

    @property
    def about(self) -> Mapping[str, Any]:
        return self._client.about

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSchema] = ()) -> ModelResponse:
        turn: dict[str, Any] = {"request": json_copy({"messages": list(messages), "tools": list(tools)})}
        with self._lock:
            self._clock += 1
            turn["sent"] = self._clock
        try:
            response = self._client.complete(messages, tools)
        except ModelError as error:
            if error.kind == "no_key":  # nothing was sent, so there is nothing to replay
                raise
            turn["error"] = {"kind": error.kind, "message": str(error), "status": error.status}
            self._keep(turn)
            raise
        turn["response"] = json_copy(response.to_dict())
        self._keep(turn)
        return response

    def _keep(self, turn: dict[str, Any]) -> None:
        with self._lock:
            self._clock += 1
            turn["answered"] = self._clock
            self._turns.append(turn)
            self._turns.sort(key=lambda t: t["sent"])
            part = self._path.with_name(self._path.name + ".part")
            part.write_text(self._text(), encoding="utf-8")
            os.replace(part, self._path)

    def _text(self) -> str:
        data = {"version": RECORDING_VERSION, "model": dict(self._client.about), "turns": self._turns}
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


class ReplayClient:
    """Answers from a recording. A request that is not the recorded one raises RecordingMismatch."""

    def __init__(self, path: str | Path) -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        version = data.get("version") if isinstance(data, dict) else None
        if version != RECORDING_VERSION:
            raise ValueError(f"{path} has version {version!r}, and this code reads {RECORDING_VERSION}. Record it again.")
        try:
            self.about: Mapping[str, Any] = data["model"]
            self._left = [(i + 1, turn, _outcome(turn)) for i, turn in enumerate(data["turns"])]
            for _, turn, _ in self._left:
                turn["sent"] + turn["answered"], turn["request"]["messages"], turn["request"]["tools"]
        except (KeyError, TypeError) as error:
            raise ValueError(f"{path} is damaged ({type(error).__name__}: {error}). Record it again.") from None
        self._count = len(self._left)
        self._lock = threading.Lock()

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSchema] = ()) -> ModelResponse:
        request = json_copy({"messages": list(messages), "tools": list(tools)})
        with self._lock:
            if not self._left:
                raise RecordingMismatch(f"The recording has {self._count} turns, and the run asks for one more.")
            # A turn has to wait only for those that were answered before it was sent.
            limit = min(turn["answered"] for _, turn, _ in self._left)
            open_turns = [item for item in self._left if item[1]["sent"] < limit]
            for item in open_turns:
                if _difference(item[1]["request"], request) is None:
                    self._left.remove(item)
                    outcome = item[2]
                    break
            else:
                number, turn, _ = open_turns[0]
                raise RecordingMismatch(
                    f"The request is not turn {number} of the recording. {_difference(turn['request'], request)}. "
                    "Record again if the change is intended."
                )
        if isinstance(outcome, ModelResponse):
            return ModelResponse.from_dict(json_copy(outcome.to_dict()))
        raise ModelError(outcome["kind"], outcome["message"], outcome["status"])

    def check_finished(self) -> None:
        """Raise RecordingMismatch if the run asked for fewer turns than were recorded."""
        with self._lock:
            if self._left:
                raise RecordingMismatch(f"The run ended with {len(self._left)} of {self._count} recorded turns not used.")


def _is_empty_recording(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("version") == RECORDING_VERSION and data.get("turns") == []


def _outcome(turn: Mapping[str, Any]) -> ModelResponse | dict[str, Any]:
    if "response" in turn:
        return ModelResponse.from_dict(turn["response"])
    return {key: turn["error"][key] for key in ("kind", "message", "status")}


def _difference(recorded: Any, asked: Any, path: str = "") -> str | None:
    """Where the first difference is, and what it is."""
    if isinstance(recorded, dict) and isinstance(asked, dict):
        for key in [*recorded, *(key for key in asked if key not in recorded)]:
            where = f"{path}.{key}" if path else key
            if key not in asked:
                return f"{where}: recorded {_short(recorded[key])}, now missing"
            if key not in recorded:
                return f"{where}: not in the recording, now {_short(asked[key])}"
            if found := _difference(recorded[key], asked[key], where):
                return found
        return None
    if isinstance(recorded, list) and isinstance(asked, list):
        for i, (left, right) in enumerate(zip(recorded, asked)):
            if found := _difference(left, right, f"{path}[{i}]"):
                return found
        if len(recorded) != len(asked):
            return f"{path}: recorded {len(recorded)} items, now {len(asked)}"
        return None
    # 1, 1.0 and True are equal in Python and not in JSON.
    if type(recorded) is type(asked) and recorded == asked:
        return None
    if isinstance(recorded, str) and isinstance(asked, str):
        # Long texts often differ only at the end: show the place.
        same = len(os.path.commonprefix([recorded, asked]))
        start = max(0, same - 20)
        return f"{path}, character {same}: recorded {_short(recorded[start:])}, now {_short(asked[start:])}"
    return f"{path}: recorded {_short(recorded)}, now {_short(asked)}"


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "..."
