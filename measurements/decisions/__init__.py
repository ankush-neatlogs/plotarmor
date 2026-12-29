"""Helpers for the offline decision measurement commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ANSWERS = "answers.jsonl"


def append_jsonl(path: Path, value: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def load_answers(folder: str | Path) -> dict[str, dict[str, Any]]:
    return {item["input_sha256"]: item for item in load_jsonl(Path(folder) / ANSWERS)}
