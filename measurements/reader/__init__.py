"""Offline recording support for the optional receipt reader."""

from __future__ import annotations

import json
from pathlib import Path

from plotarmor.judge import RecordedJudge
from plotarmor.schema import JudgeOutput

ANSWERS = "answers.jsonl"


def load_records(folder: str | Path) -> tuple[tuple[JudgeOutput, ...], dict[str, tuple[str, str]]]:
    """Load successful answers and failed input hashes from a reader recording."""
    outputs: list[JudgeOutput] = []
    failures: dict[str, tuple[str, str]] = {}
    path = Path(folder) / ANSWERS
    if not path.is_file():
        raise FileNotFoundError(path)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        item = json.loads(line)
        digest = item.get("input_sha256")
        if not isinstance(digest, str):
            raise ValueError("a reader answer has no input_sha256")
        if item.get("output") is not None:
            outputs.append(JudgeOutput.from_dict(item["output"]))
        else:
            failure = item.get("failure")
            if not isinstance(failure, dict) or not isinstance(failure.get("code"), str) or not isinstance(failure.get("why"), str):
                raise ValueError(f"reader answer {digest} has no output or failure")
            failures[digest] = failure["code"], failure["why"]
    return tuple(outputs), failures


def recorded_judge(folder: str | Path) -> RecordedJudge:
    """Return a judge that replays one reader recording without a model."""
    outputs, failures = load_records(folder)
    return RecordedJudge(outputs, failures=failures, reads_full_message=True)


__all__ = ["ANSWERS", "load_records", "recorded_judge"]


if __name__ == "__main__":
    raise SystemExit("Use python -m measurements.reader.run RUN_FOLDER --out READER_FOLDER.")
