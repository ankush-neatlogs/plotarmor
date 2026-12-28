"""Record the turns of a model once, and replay them with no network, no key and no cost.

A recording is a JSON file:

    {"version": 2, "model": {"api": ..., "model": ...}, "edited": false, "count": 1, "digest": ..., "turns": [
        {"sent": 1, "answered": 2, "request": {"messages": [...], "tools": [...]},
         "response": {...}  or  "error": {"kind", "message", "status"}}]}

`sent` and `answered` count the events of the recording. Two turns ran in parallel if one was sent
before the other was answered. A replay accepts those in any order, and all others only in theirs.

`count` and `digest` show a change by accident. They are no signature: `accept_edit` renews them, and
sets `edited`, so that nobody takes the result for what a model really said.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.canonical import MAX_INT, canonical_json

from .client import Message, ModelClient, ModelError, ModelResponse, ToolSchema, json_copy

RECORDING_VERSION = 2  # 2: the digest is made of canonical JSON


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
            _replace(self._path, self._text())

    def _text(self) -> str:
        return _file_text(dict(self._client.about), self._turns, edited=False)


class ReplayClient:
    """Answers from a recording. A request that is not the recorded one raises RecordingMismatch, and
    a file that was changed raises ValueError. `edited` tells that a person accepted a change."""

    def __init__(self, path: str | Path) -> None:
        data, self._left = _load(Path(path))
        turns, count = data["turns"], data.get("count")
        problem = None
        if count != len(turns):
            problem = f"{count} turns were recorded and it has {len(turns)}"
        elif data.get("digest") != _digest(data):
            problem = "its content does not fit its digest"
        if problem:
            raise ValueError(
                f"{path} was changed after the recording: {problem}. Restore it or record it again. If you "
                f"edited it on purpose, run: python -m plotarmor.models accept {path}"
            )
        self.about: Mapping[str, Any] = data["model"]
        self.edited: bool = data["edited"]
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
    return isinstance(data, dict) and data.get("version") == RECORDING_VERSION and data.get("turns") == [] and data.get("count") == 0


def accept_edit(path: str | Path) -> int:
    """Make a recording that was edited on purpose valid again. Returns its number of turns."""
    path = Path(path)
    data, turns = _load(path)
    _replace(path, _file_text(data["model"], data["turns"], edited=True))
    return len(turns)


def _digest(data: Mapping[str, Any]) -> str:
    content = [data["version"], data["model"], data["edited"], data["turns"]]
    return "sha256:" + hashlib.sha256(canonical_json(_exact(content)).encode()).hexdigest()


def _exact(value: Any) -> Any:
    """Canonical JSON refuses a whole number that a float cannot hold, such as a 64-bit id. A model
    may send one all the same, so it is hashed as text."""
    if isinstance(value, dict):
        return {key: _exact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_exact(item) for item in value]
    if isinstance(value, int) and abs(value) > MAX_INT:
        return {"whole number": str(value)}
    return value


def _file_text(model: Mapping[str, Any], turns: list[dict[str, Any]], *, edited: bool) -> str:
    data: dict[str, Any] = {"version": RECORDING_VERSION, "model": model, "edited": edited, "turns": turns}
    head = {key: data[key] for key in ("version", "model", "edited")}
    data = {**head, "count": len(turns), "digest": _digest(data), "turns": turns}
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _replace(path: Path, text: str) -> None:
    part = path.with_name(path.name + ".part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, path)


def _load(path: Path) -> tuple[dict[str, Any], list[tuple[int, dict[str, Any], ModelResponse | dict[str, Any]]]]:
    """The file and its turns with their number and outcome. Checks the form, not the digest."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"{path} is not complete JSON. Record it again.") from None
    version = data.get("version") if isinstance(data, dict) else None
    if version != RECORDING_VERSION:
        raise ValueError(f"{path} has version {version!r}, and this code reads {RECORDING_VERSION}. Record it again.")
    try:
        data["model"]["model"], data.setdefault("edited", False)
        turns = [(i + 1, turn, _outcome(turn)) for i, turn in enumerate(data["turns"])]
        for _, turn, _ in turns:
            turn["sent"] + turn["answered"], turn["request"]["messages"], turn["request"]["tools"]
    except (KeyError, TypeError) as error:
        raise ValueError(f"{path} is damaged ({type(error).__name__}: {error}). Record it again.") from None
    return data, turns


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
