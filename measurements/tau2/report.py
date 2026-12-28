"""What runs with a model show: success without and with guard, what guard did, and the time it took.

    python measurements/tau2/run.py --repo CHECKOUT --compare RAW_FOLDER GUARD_FOLDER [RAW_FOLDER GUARD_FOLDER ...]

Each folder is one run of the benchmark, with its `results.json`. Give the folders of all domains of one
model, in pairs. The task is the unit: its runs are averaged first. A conversation that the provider broke
is not a failure of the agent, so nothing is compared until it has run again.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from measurements.tau2 import declarations, declarations_2, tasks
from measurements.tau2.guard import sha256_of
from plotarmor.stats import Comparison, Measurement, gate, paired_difference

MARGIN = 0.02  # docs/statistics.md: the loss in task success that the gate allows
BROKEN = {"infrastructure_error", "unexpected_error"}  # of the provider or of the benchmark, not of the agent
RECORD = "plotarmor.jsonl"


def compare(folders: Sequence[Path]) -> str:
    if not folders or len(folders) % 2:
        raise SystemExit("tau2: give the folders in pairs: without guard, with guard")
    try:
        raw, guarded, records = _pairs(folders)
        activity = _what_guard_did(records)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        return f"NOT COMPARED: {error}. Check both result folders and the guard records."
    lines = []
    broken = [f"{run['key']} in {run['folder']}" for run in (*raw, *guarded) if run["ended"] in BROKEN]
    if broken:
        return f"NOT COMPARED: {len(broken)} conversations were broken by the provider and must run again: {broken}"
    for name, side in (("without guard", raw), ("with guard", guarded)):
        ended = Counter(run["ended"] for run in side)
        lines.append(
            f"{name}: {len(side)} conversations of {len({run['key'][:2] for run in side})} tasks, {100 * _mean(side, 'success'):.1f}% succeeded. They ended: {dict(ended)}"
        )
    result = paired_difference(_measurements(raw), _measurements(guarded))
    if isinstance(result, Comparison):
        ends = result.interval
        lines.append(
            f"success with guard minus without: {100 * result.estimate:+.1f} points, 95% interval {100 * ends.lower:+.1f} to "
            f"{100 * ends.upper:+.1f}, p = {result.p_value:.3f}, over {result.scenarios} tasks"
        )
    else:
        lines.append(f"success with guard minus without: no interval. {result.detail}")
    verdict = gate(result, MARGIN, "higher_is_better")
    lines.append(f"no loss above {100 * MARGIN:.0f} points: {verdict.verdict.value}. {verdict.reason}")
    lines.append(
        f"seconds for a conversation, median: {_median(raw, 'seconds'):.1f} without, {_median(guarded, 'seconds'):.1f} with guard"
    )
    return "\n".join(lines + activity)


def _pairs(folders: Sequence[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    raw, guarded, records = [], [], []
    domains: set[str] = set()
    settings = None
    for before, after in zip(folders[::2], folders[1::2], strict=True):
        if (before / RECORD).exists() or not (after / RECORD).is_file():
            raise ValueError("expected an unguarded folder followed by a guarded one")
        left, right = [json.loads((folder / "results.json").read_text(encoding="utf-8")) for folder in (before, after)]
        info = left["info"]
        domain = info["environment_info"]["domain_name"]
        if domain in domains or info != right["info"] or left["tasks"] != right["tasks"]:
            raise ValueError("duplicate domain or different benchmark settings or tasks")
        domains.add(domain)
        common = {
            k: v for k, v in info.items() if k not in {"environment_info", "language_tasks", "language_artifacts"}
        }
        if settings is not None and settings != common:
            raise ValueError("benchmark settings differ between domains")
        settings = common
        models = [info[role]["llm"] for role in ("agent_info", "user_info")]
        if info["git_commit"] != tasks.COMMIT or not all(isinstance(m, str) and m.strip() for m in models):
            raise ValueError("missing model or wrong benchmark revision")
        a, b = _runs(left), _runs(right)
        for key in a:
            if a[key]["seed"] != b[key]["seed"] or a[key]["id"] == b[key]["id"]:
                raise ValueError(f"{key}: different seeds or identical conversations")
            for run, side, folder in ((a[key], raw, before), (b[key], guarded, after)):
                ended = run["termination_reason"]
                if not ended or not _time(run["duration"]):
                    raise ValueError(f"{key}: missing end reason or invalid duration")
                reward = (run.get("reward_info") or {}).get("reward")
                if ended not in BROKEN and (type(reward) not in (int, float) or reward not in (0, 1)):
                    raise ValueError(f"{key}: missing or invalid database reward")
                side.append(
                    {
                        "key": (domain, *key),
                        "folder": folder.name,
                        "agent": info["agent_info"]["llm"],
                        "success": reward,
                        "ended": ended,
                        "seconds": run["duration"],
                    }
                )
        records.extend(_records(after, domain, right["simulations"]))
    return raw, guarded, records


def _time(value: Any) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _runs(results: dict[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
    trials = results["info"]["num_trials"]
    ids = {task["id"] for task in results["tasks"]}
    simulations = results["simulations"]
    if not ids or len(ids) != len(results["tasks"]) or type(trials) is not int or trials < 1:
        raise ValueError("invalid task list or trial count")
    if len(simulations) != len(ids) * trials:
        raise ValueError("not all scheduled conversations are present")
    for run in simulations:
        if type(run["trial"]) is not int or type(run["seed"]) is not int or not run["id"] or not run["task_id"]:
            raise ValueError("invalid trial, seed or conversation identity")
    runs = {(run["task_id"], run["trial"]): run for run in simulations}
    if runs.keys() != {(task, n) for task in ids for n in range(trials)}:
        raise ValueError("missing or duplicate task and trial")
    if len({run["id"] for run in simulations}) != len(simulations):
        raise ValueError("duplicate conversation ID")
    return runs


def _records(folder: Path, domain: str, simulations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept = {run["id"]: run for run in simulations}
    writes = {w.tool for w in declarations.DOMAINS[domain].writes}
    records = []
    for line in (folder / RECORD).read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["simulation"] not in kept:  # tau2 can discard a conversation and repeat it
            continue
        run = kept[record["simulation"]]
        sent = [
            call["name"]
            for message in run["messages"]
            if message["role"] == "assistant"
            for call in message.get("tool_calls") or []
            if call["name"] in writes
        ]
        if record["task"] != run["task_id"] or sent != [call["tool"] for call in record["calls"]]:
            raise ValueError("guard record does not match the task and its write calls")
        records.append(record)
    if Counter(r["simulation"] for r in records) != Counter(kept.keys()):
        raise ValueError("missing or duplicate guard record")
    return records


def _measurements(runs: list[dict[str, Any]]) -> list[Measurement]:
    return [
        Measurement(f"{run['key'][0]}/{run['key'][1]}", run["agent"], str(run["key"][2]), run["success"])
        for run in runs
    ]


def _mean(runs: list[dict[str, Any]], name: str) -> float:
    return statistics.fmean(run[name] for run in runs)


def _median(runs: list[dict[str, Any]], name: str) -> float:
    return statistics.median(run[name] for run in runs)


def _what_guard_did(records: list[dict[str, Any]]) -> list[str]:
    versions = {(r["declarations"], r["declarations_sha256"], r["commit"]) for r in records}
    if len(versions) != 1:
        raise ValueError("inconsistent guard versions")
    version, digest, commit = versions.pop()
    declared = {m.VERSION: m for m in (declarations, declarations_2)}
    if not commit or digest != sha256_of(declared[version]):
        raise ValueError("unknown guard revision or declarations")
    did: Counter[str] = Counter()
    decisions: Counter[str] = Counter()
    added: list[float] = []
    for_one: list[float] = []
    waited, touched = 0.0, 0
    for record in records:
        calls = record["calls"]
        if not _time(record["waited_s"]):
            raise ValueError("invalid guard wait")
        for call in calls:
            if (
                call["did"] not in ("passed", "refused", "answered")
                or not _time(call["added_ms"])
                or not _time(call["waited_s"])
            ):
                raise ValueError("invalid guard call")
            did[call["did"]] += 1
            if call["did"] != "passed":
                decisions[call["decision"]] += 1
            added.append(call["added_ms"])
        for_one.append(sum(call["added_ms"] for call in calls))
        waited += record["waited_s"]
        touched += any(call["did"] != "passed" or call["waited_s"] > 0 for call in calls)
    high = sorted(added)[min(len(added) - 1, int(0.95 * len(added)))] if added else 0.0
    return [
        f"guard: {len(for_one)} conversations, declarations and commit {[(version, digest[:12], commit[:7])]}",
        f"guard: writes {dict(did)}; not passed, by decision: {dict(decisions)}; {touched} conversations with a write that was refused, answered or delayed",
        f"guard: added time for a write, median {statistics.median(added) if added else 0:.2f} ms, 95th percentile {high:.2f} ms; "
        f"for a conversation, median {statistics.median(for_one):.2f} ms; waited {waited:.1f} s in all",
    ]
