"""JSON recording and replay for model clients."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Mapping, Sequence

from .client import ModelClient, ModelResponse

RECORDING_VERSION = 1


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _request(messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    return {"messages": list(messages), "tools": None if tools is None else list(tools)}


def _diff(expected: Any, actual: Any, path: str = "$") -> str | None:
    if type(expected) is not type(actual):
        return f"{path}: expected {type(expected).__name__}, got {type(actual).__name__}"
    if isinstance(expected, Mapping):
        for key in sorted(set(expected) | set(actual), key=str):
            if key not in expected:
                return f"{path}.{key}: unexpected value {actual[key]!r}"
            if key not in actual:
                return f"{path}.{key}: missing value (expected {expected[key]!r})"
            if (difference := _diff(expected[key], actual[key], f"{path}.{key}")):
                return difference
        return None
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return f"{path}: expected {len(expected)} items, got {len(actual)}"
        for index, (left, right) in enumerate(zip(expected, actual)):
            if (difference := _diff(left, right, f"{path}[{index}]")):
                return difference
        return None
    return None if expected == actual else f"{path}: expected {expected!r}, got {actual!r}"


class RecordingMismatch(RuntimeError):
    pass


class RecordingClient:
    """Wrap a client and append request/response pairs to a versioned JSON file."""

    def __init__(self, client: ModelClient, path: str | Path | None = None) -> None:
        self.client, self.path = client, Path(path) if path is not None else None
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        if self.path is not None and self.path.exists():
            loaded = json.loads(self.path.read_text())
            if loaded.get("version") != RECORDING_VERSION:
                raise ValueError(f"unsupported recording version {loaded.get('version')!r}")
            self.records = list(loaded.get("records") or ())

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None = None) -> ModelResponse:
        # Serialize only the bookkeeping. The underlying client remains usable by callers
        # that choose to issue requests concurrently.
        response = self.client.complete(messages, tools)
        with self._lock:
            self.records.append({"request": _request(messages, tools), "response": response.to_dict()})
            self._write()
        return response

    def _write(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"version": RECORDING_VERSION, "records": self.records}, indent=2, sort_keys=True) + "\n")

    def to_dict(self) -> dict[str, Any]:
        return {"version": RECORDING_VERSION, "records": self.records}

    def save(self, path: str | Path) -> None:
        self.path = Path(path)
        self._write()


class ReplayClient:
    """Replay a recording in order and reject the first request that differs."""

    def __init__(self, recording: str | Path | Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> None:
        if isinstance(recording, (str, Path)):
            data = json.loads(Path(recording).read_text())
        else:
            data = recording
        if isinstance(data, Mapping):
            if data.get("version") != RECORDING_VERSION:
                raise ValueError(f"unsupported recording version {data.get('version')!r}")
            self.records = list(data.get("records") or ())
        else:
            self.records = list(data)
        self._index = 0
        self._lock = threading.Lock()

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None = None) -> ModelResponse:
        actual = _request(messages, tools)
        with self._lock:
            if self._index >= len(self.records):
                raise RecordingMismatch(f"replay has no response for request {self._index + 1}")
            record = self.records[self._index]
            expected = record.get("request", {})
            if (difference := _diff(expected, actual)):
                raise RecordingMismatch(f"replay request {self._index + 1} differs: {difference}")
            self._index += 1
            return ModelResponse.from_dict(record["response"])

    @property
    def remaining(self) -> int:
        with self._lock:
            return len(self.records) - self._index
