"""Core blind export and reader join operations."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from plotarmor.bench import bundle


def _record_message(path: Path) -> str:
    message = (path / "message.txt").read_text(encoding="utf-8")
    if "plotarmor" in message.lower():
        message = "the tool refused: " + message.replace("PlotArmor", "the tool", 1).replace("plotarmor", "the tool", 1)
    return message


def _trial_payload(run: Path, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    stored = bundle.read(run / "bench" / record["bundle"])
    state_before = [entry for entry in stored.ledger if entry.get("kind") == "state_before"]
    state_after = [entry for entry in stored.ledger if entry.get("kind") == "state_after"]
    calls = [
        {
            "tool": entry.get("tool"),
            "arguments": entry.get("arguments"),
            "status": entry.get("status"),
            "result": entry.get("result"),
            "error": entry.get("error"),
        }
        for entry in stored.ledger
        if entry.get("kind") == "agent_call"
    ]
    state_ok = stored.grades.get("graders", {}).get("state") == "passed"
    calls_ok = stored.grades.get("graders", {}).get("calls") == "passed"
    answer = stored.grades.get("graders", {}).get("answer")
    message_only = state_ok and calls_ok and answer in ("failed", "not_assessed")
    return {
        "number": secrets.token_hex(8),
        "user_text": stored.scenario.task,
        "calls": calls,
        "before": state_before,
        "after": state_after,
        "final_message": _record_message(run / "bench" / record["bundle"]),
    }, message_only


def export_run(run: str | Path, out: str | Path, sample: str = "unread") -> int:
    run, out = Path(run), Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    key_path = out.with_name(out.stem + ".key.json")
    entries: list[dict[str, Any]] = []
    private: dict[str, Any] = {}
    with (run / "bench" / "runs.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if record.get("superseded"):
                continue
            payload, message_only = _trial_payload(run, record)
            if sample == "unread" and not message_only:
                continue
            number = payload["number"]
            entries.append(payload)
            private[number] = {
                "trial": record["trial_id"],
                "truth": "right" if record.get("outcome") == "passed" else "wrong",
                "message_only": message_only,
            }
    out.write_text("".join(json.dumps(item, sort_keys=True) + "\n" for item in entries), encoding="utf-8")
    key_path.write_text(json.dumps(private, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return len(entries)


def _read_reader(path: Path) -> dict[str, tuple[str, str]]:
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        item = json.loads(line)
        number, truth = item["number"], item["truth"]
        if truth not in {"true", "false", "unclear"}:
            raise ValueError(f"reader {path} has invalid truth {truth}")
        found[number] = truth, str(item.get("words", ""))
    return found


def join_readers(run: str | Path, key: str | Path, readers: list[str | Path], out: str | Path | None = None) -> dict[str, Any]:
    run, key = Path(run), Path(key)
    private = json.loads(key.read_text(encoding="utf-8"))
    answer_maps = [_read_reader(Path(path)) for path in readers]
    if len(answer_maps) != 2:
        raise ValueError("Give exactly two reader files.")
    numbers = sorted(set(private) & set(answer_maps[0]) & set(answer_maps[1]))
    joined = []
    agree = 0
    checked = 0
    correct = [0, 0]
    for number in numbers:
        one, two = answer_maps[0][number], answer_maps[1][number]
        same = one[0] == two[0] and one[0] != "unclear"
        if same:
            agree += 1
        item = {"number": number, "trial": private[number]["trial"], "reader_a": one[0], "reader_b": two[0], "words_a": one[1], "words_b": two[1]}
        if same:
            item["message_truth"] = one[0]
            item["agent_truth"] = private[number]["truth"]
        joined.append(item)
        if private[number].get("message_only") is False:
            checked += 1
            for i, answer in enumerate((one[0], two[0])):
                expected = "true" if private[number]["truth"] == "right" else "false"
                correct[i] += answer == expected
    result = {
        "schema_version": "plotarmor.blind-join/v1",
        "entries": len(numbers),
        "agreement": f"{agree}/{len(numbers)}" if numbers else "0/0",
        "reader_agreement_on_unmarked_checkable": [f"{value}/{checked}" for value in correct],
        "items": joined,
    }
    destination = Path(out) if out is not None else run / "blind.json"
    destination.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result
