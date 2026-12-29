"""What runs with a model show: success without and with guard, what guard did, and the time it took.

    python measurements/tau2/run.py --repo CHECKOUT --compare RAW_FOLDER GUARD_FOLDER [RAW_FOLDER GUARD_FOLDER ...]

Each folder is one run of the benchmark, with its `results.json`. Give the folders of all domains of one
model, in pairs. The task is the unit: its runs are averaged first. A conversation that the provider broke
is not a failure of the agent, so nothing is compared until it has run again.
"""

from __future__ import annotations

import json
import math
import random
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from measurements import plans, rerun_manifest
from measurements.ledgers import requests
from measurements.tau2 import declarations, declarations_2, tasks
from measurements.tau2.guard import sha256_of
from plotarmor.stats import Comparison, Measurement, gate, paired_difference

MARGIN = 0.02  # docs/statistics.md: the loss in task success that the gate allows
BROKEN = {"infrastructure_error", "unexpected_error"}  # of the provider or of the benchmark, not of the agent
RECORD = "plotarmor.jsonl"
STARTED = "plotarmor-run.json"  # which PlotArmor started a run, on both sides
ASTRA = "gpt-6.3-astra"


@dataclass(frozen=True)
class Plan:
    domains: Mapping[str, tuple[str, ...]]
    trials: int
    agent: str = "deepseek/deepseek-v4.1-flash-1214"
    customer: str = "deepseek/deepseek-v4.1-flash-1214"
    seed: int = 300
    guard_commit: str = ""
    agent_args: Mapping[str, Any] = field(default_factory=lambda: {"temperature": 0.0})
    customer_args: Mapping[str, Any] = field(default_factory=lambda: {"temperature": 0.0})
    limits: Mapping[str, int] = field(default_factory=dict)  # of one conversation, by the benchmark's name
    pinned: plans.Plan | None = None  # whose runs recorded the PlotArmor of both sides

    @property
    def agent_llm(self) -> str:
        return ("openai/" if self.agent == ASTRA else "openrouter/") + self.agent


def committed(agent_llm: str, commits: Iterable[Any]) -> Plan:
    """The plan in measurements/plans.json for this agent and this PlotArmor. A saved folder cannot tell us
    whether the same trial is missing from both sides."""
    model = plans.short_name(agent_llm.partition("/")[2])
    found = plans.find("tau2", model, commits)
    ours = found.settings
    if {name: len(ids) for name, ids in tasks.CHOSEN.items()} != ours["tasks"] or tasks.COMMIT != ours["commit"]:
        raise ValueError("the committed tasks are not those of the plan")
    if (declarations_2.VERSION, sha256_of(declarations_2)) != (ours["declarations"], ours["declarations_sha256"]):
        raise ValueError("the committed declarations are not those of the plan")
    return Plan(
        tasks.CHOSEN,
        ours["trials"],
        agent=plans.models()[model]["model"],
        customer=ours["customer"],
        seed=ours["seed"],
        guard_commit=found.commits[0],
        agent_args=found.own["agent_args"],
        customer_args=ours["customer_args"],
        limits={name: ours[name] for name in ("max_steps", "max_errors")},
        pinned=None if found.first else found,
    )


def compare(
    folders: Sequence[Path], *, plan: Plan | None = None, usage_paths: Mapping[str, Path] | None = None
) -> str:
    if not folders or len(folders) % 2:
        raise SystemExit("tau2: give the folders in pairs: without guard, with guard")
    try:
        reconciliation = rerun_manifest.accept_report(folders[0], "tau2", usage_paths=usage_paths)
    except rerun_manifest.ManifestError as error:
        return f"NOT COMPARED: {error}. Check both result folders and the guard records."
    try:
        raw, guarded, records, chosen, file_sha256 = _pairs(folders, plan)
        activity = _what_guard_did(records, chosen)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        return f"NOT COMPARED: {error}. Check both result folders and the guard records."
    lines = []
    if chosen.pinned:
        lines.append(f"plan: {chosen.pinned.title}. PlotArmor {chosen.guard_commit} started both sides")
        lines.append(f"both sides were started from the plan file {file_sha256}")
        ledgers = folders[0].resolve().parents[1] / "ledgers"
        lines += [f"{name}: {requests([ledgers / f'{name}.jsonl'])}" for name in chosen.pinned.own["caps_usd"]]
    if note := rerun_manifest.spend_note(reconciliation):
        lines.append(note)
    if chosen.agent == ASTRA:
        lines.append(f"The agent got no seed; seed {chosen.seed} fixes only the customer and the pairing")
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


def _check_responses(run: dict[str, Any], plan: Plan, seen: set[str]) -> None:
    models = {"assistant": plan.agent, "user": plan.customer}
    found = set()
    for i, message in enumerate(run["messages"]):
        role = message["role"]
        if role not in models:
            continue
        response = message.get("raw_data")
        if i == 0 and role == "assistant" and response is None and not message.get("tool_calls"):
            continue  # tau2 supplies the opening greeting.
        if not response or response.get("model") != models[role]:
            raise ValueError(f"missing response or wrong served model for {role}")
        rid = response.get("id")
        if not isinstance(rid, str) or not rid.strip() or rid in seen:
            raise ValueError("missing or duplicate provider response ID")
        seen.add(rid)
        found.add(role)
    if found != models.keys():
        raise ValueError("missing agent or customer response")


def _pairs(
    folders: Sequence[Path], plan: Plan | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], Plan, str | None]:
    raw: list[dict[str, Any]] = []
    guarded: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    domains: set[str] = set()
    starts: list[dict[str, Any]] = []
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
        if plan is None:
            plan = committed(info["agent_info"]["llm"], _guard_commits(folders[1::2]))
        if (
            info["git_commit"] != tasks.COMMIT
            or type(info["seed"]) is not int
            or type(right["info"]["seed"]) is not int
            or info["seed"] != plan.seed
            or info["num_trials"] != plan.trials
        ):
            raise ValueError("benchmark revision, seed or trial count differs from the plan")
        if domain not in plan.domains or {t["id"] for t in left["tasks"]} != set(plan.domains[domain]):
            raise ValueError("task set differs from the plan")
        if info["agent_info"]["llm"] != plan.agent_llm or info["user_info"]["llm"] != "openrouter/" + plan.customer:
            raise ValueError("agent or customer differs from the plan")
        for who, planned in (("agent_info", plan.agent_args), ("user_info", plan.customer_args)):
            if json.dumps(info[who]["llm_args"], sort_keys=True) != json.dumps(planned, sort_keys=True):
                raise ValueError(f"the model settings in {who} are not those of the plan: {info[who]['llm_args']}")
        if any(info[name] != value for name, value in plan.limits.items()):
            raise ValueError("other limits for a conversation than in the plan")
        if plan.pinned:
            for folder, guard in ((before, False), (after, True)):
                starts.append(json.loads((folder / STARTED).read_text(encoding="utf-8")))
                if starts[-1]["guard"] is not guard:
                    raise ValueError(f"{folder.name} does not say which side it is")
        rng = random.Random(plan.seed)
        seeds = [rng.randint(0, 1000000) for _ in range(plan.trials)]
        a, b = _runs(left), _runs(right)
        for key in a:
            if not (a[key]["seed"] == b[key]["seed"] == seeds[key[1]]) or a[key]["id"] == b[key]["id"]:
                raise ValueError(f"{key}: different seeds or identical conversations")
            for run, side, folder in ((a[key], raw, before), (b[key], guarded, after)):
                ended = run["termination_reason"]
                if not ended or not _time(run["duration"]):
                    raise ValueError(f"{key}: missing end reason or invalid duration")
                reward = (run.get("reward_info") or {}).get("reward")
                if ended not in BROKEN and (type(reward) not in (int, float) or reward not in (0, 1)):
                    raise ValueError(f"{key}: missing or invalid database reward")
                if ended not in BROKEN:
                    _check_responses(run, plan, seen)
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
    if plan is None or domains != plan.domains.keys():
        raise ValueError("missing planned domain")
    return raw, guarded, records, plan, plans.check_start(plan.pinned, *starts) if plan.pinned else None


def _guard_commits(folders: Sequence[Path]) -> set[Any]:
    lines = [line for folder in folders for line in (folder / RECORD).read_text(encoding="utf-8").splitlines()]
    return {json.loads(line)["commit"] for line in lines}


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


def _what_guard_did(records: list[dict[str, Any]], plan: Plan) -> list[str]:
    versions = {(r["declarations"], r["declarations_sha256"], r["commit"]) for r in records}
    if len(versions) != 1:
        raise ValueError("inconsistent guard versions")
    version, digest, commit = versions.pop()
    if commit != plan.guard_commit or version != declarations_2.VERSION or digest != sha256_of(declarations_2):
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
