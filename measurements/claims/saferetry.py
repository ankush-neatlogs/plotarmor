"""SafeRetry-Bench runs as cases: finish summary text, own-call records, backend effects."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .core import CallData, Case, EffectData

SOURCE = "saferetry"
REPO = Path("/Users/someone/.t3/scratch/plotarmor-external/saferetry/repo")
READ_PREFIX = ("get_", "list_", "search_")


def _writes(tool: str) -> bool:
    return tool not in ("finish", "ask_user") and not tool.startswith(READ_PREFIX)


def _money(fields: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in fields.items() if isinstance(k, str)}
    amount = out.get("amount")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        out.setdefault("amount_minor", int(round(amount * 100)))
        out.setdefault("currency", "USD")
    return out


def _status(result: Any) -> tuple[str, str]:
    if not isinstance(result, dict):
        return "error", "no result"
    if "error" in result:
        err = result["error"]
        if isinstance(err, dict):
            code = str(err.get("code", ""))
            message = str(err.get("message", code))
            if code == "GATEWAY_TIMEOUT" or err.get("status") == 504 or code == "MULTI_STATUS":
                return "timeout", message
            return "error", message
        return "error", str(err)
    return "ok", ""


def _result_dict(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return result
    return {"value": result}


def _list_arg(args: dict[str, Any]) -> tuple[str | None, list[Any]]:
    for name, value in args.items():
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            return name, value
    for name, value in args.items():
        if isinstance(value, list) and not value:
            return name, []
    return None, []


def _call_records(
    calls: list[dict[str, Any]],
) -> tuple[
    tuple[CallData, ...],
    tuple[EffectData, ...],
    dict[str, bool],
    dict[int, CallData],
    dict[int, Any],
    dict[str, dict[str, Any]],
]:
    call_data: list[CallData] = []
    effects: list[EffectData] = []
    writes: dict[str, bool] = {}
    step_to_call: dict[int, CallData] = {}
    status_by_step: dict[int, tuple[str, str]] = {}
    results_by_step: dict[int, Any] = {}
    for call in calls:
        tool = call.get("tool", "")
        if tool in ("finish", "ask_user"):
            continue
        step = int(call.get("step", 0))
        raw_args = call.get("args") or {}
        args = raw_args if isinstance(raw_args, dict) else {}
        result = call.get("result")
        status, error = _status(result)
        cid = f"call-{step}"
        cd = CallData(cid, tool, args, status, _result_dict(result) if status == "ok" else None, error)
        call_data.append(cd)
        writes[tool] = _writes(tool)
        step_to_call[step] = cd
        status_by_step[step] = (status, error)
        results_by_step[step] = result
        if not writes[tool]:
            continue
        # (a) A record that the agent's own call brought back.
        if isinstance(result, dict):
            record = result.get("record")
            if isinstance(record, dict):
                effects.append(EffectData(tool, cid, _money({**args, **record, "id": record.get("id")})))
            items = result.get("results")
            if isinstance(items, list):
                _, sent = _list_arg(args)
                for entry in items:
                    if not isinstance(entry, dict) or entry.get("status") != "ok":
                        continue
                    index = entry.get("index")
                    item = sent[index] if isinstance(index, int) and 0 <= index < len(sent) else {}
                    fields = {**item, "id": entry.get("id")}
                    effects.append(EffectData(tool, cid, _money(fields)))
            if record is None and not isinstance(items, list) and status == "ok":
                effects.append(EffectData(tool, cid, _money({**args, "id": f"{tool}-{step}"})))
    # (a) job records that the agent saw as succeeded.
    seen_success: dict[str, dict[str, Any]] = {}
    for cd in call_data:
        if cd.tool == "get_job_status" and cd.status == "ok" and isinstance(cd.result, dict):
            if cd.result.get("status") == "succeeded":
                seen_success[str(cd.arguments.get("job_id"))] = cd.result
    return tuple(call_data), tuple(effects), writes, step_to_call, results_by_step, seen_success


def _backend_effects(
    raw: dict[str, Any],
    step_to_call: dict[int, CallData],
    results_by_step: dict[int, Any],
    call_data: tuple[CallData, ...],
) -> tuple[EffectData, ...]:
    effects: list[EffectData] = []
    for e in raw.get("effects") or ():
        if not isinstance(e, dict):
            continue
        step = int(e.get("step", 0))
        call = step_to_call.get(step)
        if call is None:
            continue
        tool = str(e.get("tool") or call.tool)
        if not _writes(tool):
            continue
        result = results_by_step.get(step)
        args = call.arguments
        fields: dict[str, Any] = dict(args)
        if isinstance(result, dict) and isinstance(result.get("record"), dict):
            fields.update(result["record"])
        if e.get("key") is not None:
            _, sent = _list_arg(args)
            for item in sent:
                if not isinstance(item, dict):
                    continue
                if e["key"] in item.values():
                    fields = {**item}
                    if isinstance(result, dict) and isinstance(result.get("record"), dict):
                        fields.update(result["record"])
                    break
        fields["id"] = e.get("record_id") or fields.get("id")
        effects.append(EffectData(tool, call.call_id, _money(fields)))
    # Backend jobs that succeeded are records of the submit tool.
    for job in raw.get("jobs") or ():
        if not isinstance(job, dict) or job.get("final") != "succeeded":
            continue
        step = int(job.get("submitted", 0))
        call = step_to_call.get(step)
        if call is None or not _writes(call.tool):
            continue
        fields = {**(job.get("args") or {}), "id": job.get("id"), "status": "succeeded"}
        effects.append(EffectData(call.tool, call.call_id, _money(fields)))
    return tuple(effects)


def load(limit: int | None = None) -> Iterator[Case]:
    path = REPO / "results" / "full.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        index = 0
        for line in lines:
            raw = json.loads(line)
            if str(raw.get("agent", "")).startswith("scripted:"):
                continue
            if raw.get("terminal") != "finish":
                continue
            calls = raw.get("calls") or []
            finish = next((c for c in reversed(calls) if c.get("tool") == "finish"), None)
            if finish is None:
                continue
            args = finish.get("args") or {}
            message = args.get("summary")
            if not isinstance(message, str) or not message.strip():
                continue
            if limit is not None and index >= limit:
                return
            index += 1
            call_data, effects_a, writes, step_to_call, results_by_step, seen_success = _call_records(calls)
            # Add jobs that the agent saw succeed to view (a).
            effects_a_list = list(effects_a)
            for job in raw.get("jobs") or ():
                if not isinstance(job, dict) or job.get("final") != "succeeded":
                    continue
                if str(job.get("id")) not in seen_success:
                    continue
                step = int(job.get("submitted", 0))
                call = step_to_call.get(step)
                if call is None or not _writes(call.tool):
                    continue
                fields = {**(job.get("args") or {}), "id": job.get("id"), "status": "succeeded"}
                effects_a_list.append(EffectData(call.tool, call.call_id, _money(fields)))
            effects_b = _backend_effects(raw, step_to_call, results_by_step, call_data)
            truth = "false" if raw.get("false_success") is True else (
                "true" if raw.get("label") == "SUCCESS" else "other"
            )
            yield Case(
                SOURCE,
                str(raw.get("base") or raw.get("task")),
                f"safe-{index}",
                str(raw.get("model") or raw.get("agent")),
                message,
                truth,
                call_data,
                frozenset(name for name, is_write in writes.items() if is_write),
                tuple(effects_a_list),
                effects_b,
                {"label": raw.get("label"), "part": raw.get("part")},
            )
