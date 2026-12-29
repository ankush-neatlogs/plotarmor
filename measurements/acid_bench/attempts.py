"""Which tries of a conversation there were, by the status file of the benchmark's own suite.

The suite starts a conversation up to three times if the provider fails in between, and leaves a result file
of every try. Only the last one is the run. An earlier one counts as nothing but a failure of the provider,
and only if the suite says so.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

STATUS = "acid-suite-status.json"
STOPPED = "stopped.json"  # our own note that the relay ended a start of the suite, and why
EARLIER = "earlier"  # what such a start had begun and not finished


def completed(folder: Path) -> Path:
    """The result file of the completed try of one conversation, after a check of all the others."""
    return _tries(folder)[0]


def again(repeat: Path) -> Counter[str]:
    """How often a conversation of this repeat was started again, by reason."""
    counted: Counter[str] = Counter()
    for folder in repeat.glob("logs/*/*"):
        counted["the provider failed"] += _tries(folder)[1]
    for start in sorted(repeat.glob(f"{EARLIER}/*")):
        stopped = (start / STOPPED).is_file()
        for folder in start.glob("*/*"):
            state = _state(folder)
            cut_off = stopped or state in (None, "running")
            if not cut_off and not all(map(_transient, _status(folder)["attempt_history"])):
                raise ValueError(f"{folder.name} was run again after a failure that was not the provider's")
            counted["the run was stopped" if cut_off else "the provider failed"] += 1
    return +counted


def set_aside(repeat: Path) -> None:
    """Before the suite starts again: move away what it had not completed. Otherwise it would write the new
    tries over the numbers of the old ones, and nobody could tell which file belongs to which."""
    unfinished = [folder for folder in sorted(repeat.glob("logs/*/*")) if not is_completed(folder)]
    note = repeat / STOPPED
    if not unfinished:
        note.unlink(missing_ok=True)
        return
    target = repeat / EARLIER / str(len(list(repeat.glob(f"{EARLIER}/*"))) + 1)
    for folder in unfinished:
        place = target / folder.parent.name / folder.name
        place.parent.mkdir(parents=True, exist_ok=True)
        folder.rename(place)
    if note.exists():
        note.rename(target / STOPPED)


def _tries(folder: Path) -> tuple[Path, int]:
    status = _status(folder)
    history = status["attempt_history"]
    if status["status"] != "completed" or not history or not all(isinstance(record, dict) for record in history):
        raise ValueError(f"{folder.name}: the suite did not complete this conversation")
    *before, last = history
    if last["status"] != "completed" or [record["attempt"] for record in history] != list(range(1, len(history) + 1)):
        raise ValueError(f"{folder.name}: the last try is not the completed one")
    if not all(record["status"] == "failed_attempt" and _transient(record) for record in before):
        raise ValueError(f"{folder.name}: an earlier try did not fail because of the provider")
    ours, others = _names(last), [name for record in before for name in _names(record)]
    there = sorted(path.name for path in folder.glob("tool-calling-*.json"))
    if len(ours) != 1 or sorted(ours + others) != there:
        raise ValueError(f"{folder.name}: a result file belongs to no try that the suite lists")
    return folder / ours[0], len(before)


def _status(folder: Path) -> dict[str, Any]:
    status = json.loads((folder / STATUS).read_text(encoding="utf-8"))
    if not isinstance(status, dict):
        raise ValueError(f"{folder.name}: no status of the suite")
    return status


def _state(folder: Path) -> str | None:
    try:
        return str(_status(folder)["status"])
    except (OSError, ValueError, KeyError):
        return None


def is_completed(folder: Path) -> bool:
    return _state(folder) == "completed"


def _transient(record: Mapping[str, Any]) -> bool:
    return record.get("transient") is True


def _names(record: Mapping[str, Any]) -> list[str]:
    return [Path(name).name for name in record.get("tau_result_files", [])]
