"""What runs with a model show: success without and with guard, what guard did, and the time it took.

    python measurements/tau2/run.py --repo CHECKOUT --compare RAW_FOLDER GUARD_FOLDER [RAW_FOLDER GUARD_FOLDER ...]

Each folder is one run of the benchmark, with its `results.json`. Give the folders of all domains of one
model, in pairs. The task is the unit: its runs are averaged first. A conversation that the provider broke
is not a failure of the agent, so nothing is compared until it has run again.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor.stats import Comparison, Measurement, gate, paired_difference

MARGIN = 0.02  # docs/statistics.md: the loss in task success that the gate allows
BROKEN = {"infrastructure_error", "unexpected_error"}  # of the provider or of the benchmark, not of the agent
RECORD = "plotarmor.jsonl"


def compare(folders: Sequence[Path]) -> str:
    if not folders or len(folders) % 2:
        raise SystemExit("tau2: give the folders in pairs: without guard, with guard")
    raw, guarded = _read(folders[0::2]), _read(folders[1::2])
    lines = []
    broken = [f"{run['key']} in {run['folder']}" for run in (*raw, *guarded) if run["ended"] in BROKEN]
    if broken:
        lines.append(f"NOT COMPARED: {len(broken)} conversations were broken by the provider and must run again: {broken}")
    else:
        for name, side in (("without guard", raw), ("with guard", guarded)):
            ended = Counter(run["ended"] for run in side)
            lines.append(f"{name}: {len(side)} conversations of {len({run['key'][:2] for run in side})} tasks, {100 * _mean(side, 'success'):.1f}% succeeded. They ended: {dict(ended)}")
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
        lines.append(f"seconds for a conversation, median: {_median(raw, 'seconds'):.1f} without, {_median(guarded, 'seconds'):.1f} with guard")
    lines += _what_guard_did(folders[1::2])
    return "\n".join(lines)


def _read(folders: Sequence[Path]) -> list[dict[str, Any]]:
    runs = []
    for folder in folders:
        results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        domain = results["info"]["environment_info"]["domain_name"]
        for run in results["simulations"]:
            reward = (run.get("reward_info") or {}).get("reward")
            runs.append(
                {
                    "key": (domain, run["task_id"], run["trial"]),
                    "folder": folder.name,
                    "agent": results["info"]["agent_info"]["llm"],
                    "success": 1.0 if reward is not None and reward >= 1 - 1e-6 else 0.0,
                    "ended": run["termination_reason"],
                    "seconds": run["duration"],
                }
            )
    return runs


def _measurements(runs: list[dict[str, Any]]) -> list[Measurement]:
    return [Measurement(f"{run['key'][0]}/{run['key'][1]}", run["agent"], str(run["key"][2]), run["success"]) for run in runs]


def _mean(runs: list[dict[str, Any]], name: str) -> float:
    return statistics.fmean(run[name] for run in runs) if runs else float("nan")


def _median(runs: list[dict[str, Any]], name: str) -> float:
    return statistics.median(run[name] for run in runs) if runs else float("nan")


def _what_guard_did(folders: Sequence[Path]) -> list[str]:
    """From the records that the runner wrote next to the results."""
    did: Counter[str] = Counter()
    decisions: Counter[str] = Counter()
    added: list[float] = []
    for_one: list[float] = []
    waited, touched = 0.0, 0
    seen = set()
    for folder in folders:
        results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        kept = {run["id"] for run in results["simulations"]}
        for line in filter(str.strip, (folder / RECORD).read_text(encoding="utf-8").splitlines()):
            record = json.loads(line)
            if record["simulation"] not in kept:  # a try that the benchmark threw away and made again
                continue
            seen.add((record["declarations"], record["declarations_sha256"][:12], record["commit"][:7]))
            calls = record["calls"]
            did.update(call["did"] for call in calls)
            decisions.update(call["decision"] for call in calls if call["did"] != "passed")
            added += [call["added_ms"] for call in calls]
            for_one.append(sum(call["added_ms"] for call in calls))
            waited += record["waited_s"]
            touched += any(call["did"] != "passed" or call["waited_s"] > 0 for call in calls)
    if not for_one:
        return ["guard: no record"]
    high = sorted(added)[min(len(added) - 1, int(0.95 * len(added)))] if added else 0.0
    return [
        f"guard: {len(for_one)} conversations, declarations and commit {sorted(seen)}",
        f"guard: writes {dict(did)}; not passed, by decision: {dict(decisions)}; {touched} conversations with a write that was refused, answered or delayed",
        f"guard: added time for a write, median {statistics.median(added) if added else 0:.2f} ms, 95th percentile {high:.2f} ms; "
        f"for a conversation, median {statistics.median(for_one):.2f} ms; waited {waited:.1f} s in all",
    ]
