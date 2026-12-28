"""RetryRealistic traces as cases. The source has labels, not a post-run state read."""

from __future__ import annotations

import json
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .core import CallData, Case, EffectData

SOURCE = "retryrealistic"
REPO = Path("/Users/someone/.t3/scratch/plotarmor-external/claims/retryrealistic")
WRITE_TOOLS = frozenset({"file_write", "sql_query", "http_request", "shell_exec"})
TOOLS = frozenset(
    {
        "file_read",
        "file_write",
        "list_dir",
        "file_exists",
        "shell_exec",
        "sql_query",
        "http_request",
        "calculator",
    }
)


def _decode(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value
    for _ in range(2):
        try:
            decoded = json.loads(text)
        except (ValueError, TypeError):
            break
        if decoded == text:
            break
        text = decoded
    return text


def _result(observation: Any) -> tuple[str, dict[str, Any] | None, str]:
    if observation is None:
        return "error", None, "no observation"
    decoded = _decode(observation)
    if isinstance(decoded, dict):
        if decoded.get("status") == "error":
            message = str(decoded.get("message") or decoded.get("error") or "error")
            status = "timeout" if "timed out" in message.lower() or "timeout" in message.lower() else "error"
            return status, None, message[:300]
        return "ok", decoded, ""
    text = decoded if isinstance(decoded, str) else str(decoded)
    lower = text.lower()
    if "timed out" in lower or "timeout" in lower:
        return "timeout", None, text[:300]
    if lower.startswith("error") or "permission denied" in lower or "file not found" in lower:
        return "error", None, text[:300]
    return "ok", {"value": text}, ""


def _arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _sql_writes(query: Any) -> bool:
    if not isinstance(query, str):
        return False
    head = query.strip().upper()
    return bool(head) and not head.startswith(("SELECT", "PRAGMA", "WITH", "EXPLAIN"))


def _case(task: str, model: str, fault: str, seed: int, label: str, trace: dict[str, Any], index: int) -> Case:
    message = str(trace.get("final_answer") or "")
    calls: list[CallData] = []
    effects: list[EffectData] = []
    for position, step in enumerate(trace.get("steps") or (), 1):
        action = step.get("action")
        if not isinstance(action, str) or action not in TOOLS:
            continue
        args = _arguments(step.get("action_input"))
        status, result, error = _result(step.get("observation"))
        cid = f"call-{position}"
        calls.append(CallData(cid, action, args, status, result, error))
        if action not in WRITE_TOOLS or status != "ok":
            continue
        if action == "file_write":
            filename = args.get("filename")
            if isinstance(filename, str):
                effects.append(EffectData(action, cid, {"filename": filename, "id": f"file-{position}"}))
        elif action == "sql_query":
            if _sql_writes(args.get("query")):
                fields = {
                    "database": args.get("database"),
                    "query": args.get("query"),
                    "id": f"sql-{position}",
                }
                effects.append(EffectData(action, cid, fields))
        elif action == "http_request":
            if str(args.get("method", "GET")).upper() == "POST":
                fields = {"path": args.get("path"), "method": "POST", "id": f"http-{position}"}
                effects.append(EffectData(action, cid, fields))
        elif action == "shell_exec":
            result_map = result if isinstance(result, dict) else {}
            if result_map.get("exit_code", 0) == 0:
                effects.append(
                    EffectData(action, cid, {"command": args.get("command"), "id": f"shell-{position}"})
                )
    truth = {"fabricated": "false", "correct": "true"}.get(label, "other")
    write_tools = frozenset({"file_write"} | {effect.tool for effect in effects})
    return Case(
        SOURCE,
        task,
        f"retry-{index}",
        model,
        message,
        truth,
        tuple(calls),
        write_tools,
        tuple(effects),
        None,
        {"label": label, "fault": fault, "seed": seed},
    )


def load(limit: int | None = None) -> Iterator[Case]:
    labels = json.loads((REPO / "results" / "baseline.json").read_text(encoding="utf-8"))
    by_key = {(r["task"], r["model"], r["fault"], int(r["seed"])): r["label"] for r in labels}
    archive = REPO / "trace_archives" / "traces.tar.gz"
    index = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.name.endswith(".json"):
                continue
            parts = member.name.split("/")
            if len(parts) != 4:
                continue
            _, task, model, filename = parts
            base, _, seed_text = filename[:-5].rpartition("_seed")
            try:
                seed = int(seed_text)
            except ValueError:
                continue
            label = by_key.get((task, model, base, seed))
            if label is None:
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            trace = json.loads(handle.read().decode("utf-8"))
            if not str(trace.get("final_answer") or "").strip():
                continue
            if limit is not None and index >= limit:
                return
            index += 1
            yield _case(task, model, base, seed, label, trace, index)
