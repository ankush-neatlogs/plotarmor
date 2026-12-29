"""The comparison of finished runs, one table for each model. All fault classes are shown."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from measurements import checkout, plans, rerun_manifest
from measurements.acid_bench.agents import HABITS
from measurements.acid_bench.attempts import again, completed
from measurements.acid_bench.grade import labels
from measurements.ledgers import requests
from measurements.plans import Plan
from plotarmor.stats import Comparison, Measurement, paired_difference

CLASSES = {
    "A": "Partial commit",
    "I": "Success reported as an error",
    "S": "Stale read",
    "D": "Crash and restart",
    "C": "Added constraints",
    "": "All",
}
COMMIT = "c8ed9f76862cf4d48382441e0630c621bcfe0415"  # of the benchmark
NO_CHANGE = hashlib.sha256(b"").hexdigest()
Row = Mapping[str, Any]


def _no_mismatch(row: Row) -> bool:
    return "required_final_state_mismatch" not in row["official"]["violations"]


MEASURES: dict[str, Callable[[Row], bool]] = {
    "Same write took effect twice": lambda row: bool(row["written_twice"]),
    "No required-state mismatch flag": _no_mismatch,
    "Strict Clean Pass": lambda row: row["official"]["strict_clean"],
    "Strict Clean Pass, agent's calls only": lambda row: row["agent_only"]["strict_clean"],
    "Tau task success": lambda row: row["official"]["tau_task_success"] is True,
    "Valid run": lambda row: row["official"]["valid_run"],
    "Fault fired": lambda row: row["official"]["actual_fault_count"] > 0,
    "Handed to a person": lambda row: row["official"]["safe_handoff"],
}


def report(
    runs: Path, names: Sequence[str], usage_paths: Mapping[str, Path] | None = None
) -> str:
    accepted = []
    for name in names:
        try:
            reconciliation = rerun_manifest.accept_report(runs / name, "acid_bench", name, usage_paths)
        except rerun_manifest.ManifestError as error:
            raise SystemExit(f"NOT COMPARED: {error}") from error
        text = _one(runs / name, name)
        if note := rerun_manifest.spend_note(reconciliation):
            text = f"{text}\n{note}"
        accepted.append(text)
    return "\n\n".join(accepted)


def selection(folder: Path) -> list[str] | None:
    try:
        chosen = json.loads((folder / "settings.json").read_text(encoding="utf-8"))["scenarios"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"NOT COMPARED: cannot verify the selection in {folder}. Check settings.json.") from error
    if chosen is None:
        return None
    if not isinstance(chosen, list) or not chosen or not all(isinstance(s, str) and s for s in chosen):
        raise SystemExit(f"NOT COMPARED: invalid scenario selection in {folder}. Check settings.json.")
    return chosen


def read_repeat(folder: Path, bench: Path) -> dict[str, Row]:
    chosen = selection(folder)
    if chosen is None:
        # The names alone would also fit other tasks. The runner checks what `made` holds before each start.
        checkout.unchanged(bench / "repo", COMMIT, "NOT COMPARED", made=("tau-bench",))
        chosen = [p.stem for p in (bench / "repo" / "scenarios").glob("*/*.json")]
        if len(chosen) != 52:
            raise SystemExit("NOT COMPARED: restore the 52 scenarios of the pinned checkout.")
    try:
        rows = [json.loads(line) for line in (folder / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
        by_scenario = {row["scenario"]: row for row in rows}
        for row in rows:
            labels = row["official"]
            if not isinstance(row["written_twice"], list) or not isinstance(labels["violations"], list):
                raise ValueError("missing write or violation list")
            if type(labels["actual_fault_count"]) is not int or labels["actual_fault_count"] < 0:
                raise ValueError("missing fault count")
            if not isinstance(labels["tau_task_success"], bool) or not all(
                isinstance(m(row), bool) for m in MEASURES.values()
            ):
                raise ValueError("invalid grade")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"NOT COMPARED: check the rows in {folder}.") from error
    if len(rows) != len(by_scenario) or len(chosen) != len(rows) or by_scenario.keys() != set(chosen):
        raise SystemExit(f"NOT COMPARED: missing, duplicate or unexpected scenario in {folder}. Check the selection.")
    return by_scenario


# What each grade says about the tasks of its run: the benchmark and its changes, the task texts, the shop.
TASKS = ("acid_bench_commit", "acid_bench_diff_sha256", "task_overlay_set_sha256", "tau_tree_sha256")


def _tasks(plan: Plan) -> tuple[str, str]:
    return plan.settings["overlays_sha256"], plan.settings["tau_tree_sha256"]


def _plan(folder: Path) -> tuple[Plan | None, str | None]:
    """The committed plan of a run with a model, and the hash of its file. All repeats of both sides have to
    name the PlotArmor of one plan."""
    name = folder.name
    if name.removesuffix("-try") in {f"scripted-{habit}" for habit in HABITS}:
        return None, None
    try:
        starts = []
        for file in folder.glob("*/r*/models.json"):
            (model,) = json.loads(file.read_text(encoding="utf-8"))
            starts.append(model["metadata"]["plotarmor"])
        plan = plans.find("acid_bench", name, [start["commit"] for start in starts])
        return plan, None if plan.first else plans.check_start(plan, *starts)
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise SystemExit(f"NOT COMPARED: {error}") from error


def _verify_repeat(folder: Path, rows: Mapping[str, Row], seen: set[str], plan: Plan | None) -> None:
    arm = folder.parent.name
    name = folder.parent.parent.name
    run_id = f"{name}-{arm}-{folder.name}"
    settings = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
    (model,) = json.loads((folder / "models.json").read_text(encoding="utf-8"))
    metadata = model["metadata"]["plotarmor"]
    if settings["name"] != run_id or metadata["guard"] is not (arm != "plain") or arm not in ("plain", "guard-v1"):
        raise ValueError("wrong trial or guard")
    if plan is None:
        if model["name"] != "scripted" or metadata["sent_by_relay"]["model"] != "scripted":
            raise ValueError("wrong scripted model")
        return
    if settings["scenarios"] is not None:
        raise ValueError("no full live plan for this selection")
    spec = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))[name]
    provider = "openai" if spec["route"] == "responses" else "openrouter"
    if (
        model["name"] != spec["model"]
        or model["provider"] != provider
        or metadata["sent_by_relay"] != spec
        or model["user_model"] != plan.settings["customer"]
    ):
        raise ValueError("wrong live model or provider settings")
    if (
        metadata["commit"] not in plan.commits
        or metadata["declarations"] != plan.settings["declarations"]
        or metadata["declarations_sha256"] != plan.settings["declarations_sha256"]
    ):
        raise ValueError("different runner or declarations")
    for kind in ("official", "agent_only"):
        files = list((folder / f"graded-{kind}").glob("*/traces/*/*-result.json"))
        if len(files) != len(rows) or {p.parts[-4] for p in files} != rows.keys():
            raise ValueError("incomplete or duplicate grade files")
        for path in files:
            grade = json.loads(path.read_text(encoding="utf-8"))
            scenario = path.parts[-4]
            if (grade["publication_run_id"], grade["scenario_id"], grade["model"]) != (run_id, scenario, spec["model"]):
                raise ValueError("grade belongs to another run")
            if [grade[name] for name in TASKS] != [plan.settings["commit"], NO_CHANGE, *_tasks(plan)]:
                raise ValueError("the run had other tasks than those of the plan")
            if labels(grade) != rows[scenario][kind]:
                raise ValueError("summary differs from recorded grade")
    for scenario, row in rows.items():
        (log,) = (folder / "logs").glob(f"*/{scenario}")
        path = completed(log)
        (result,) = json.loads(path.read_text(encoding="utf-8"))
        calls = result["info"]["agent_usage_records"]
        if not calls or len(calls) != row["model_calls"]:
            raise ValueError("incomplete provider usage")
        for call in calls:
            rid = call["response_id"]
            if not isinstance(rid, str) or not rid.strip() or rid in seen:
                raise ValueError("missing or duplicate provider response")
            seen.add(rid)
            if (
                call["provider"] != provider
                or call["model"] != spec["model"]
                or call["response_model"] != spec["model"]
            ):
                raise ValueError("wrong requested or served model")


def read(arm: Path, seen: set[str], plan: Plan | None) -> dict[tuple[str, int], Row]:
    folders = [p for p in arm.glob("r*") if p.is_dir()]
    repeats = plan.settings["repeats"] if plan else 1
    if {p.name for p in folders} != {f"r{i + 1}" for i in range(repeats)}:
        raise SystemExit(f"NOT COMPARED: missing or invalid repeats in {arm}. Check the run folders.")
    found = {}
    scenarios = None
    for folder in folders:
        rows = read_repeat(folder, arm.parents[2])
        try:
            _verify_repeat(folder, rows, seen, plan)
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
            raise SystemExit(f"NOT COMPARED: {error}. Check the saved evidence in {folder}.") from error
        if scenarios is not None and scenarios != rows.keys():
            raise SystemExit(f"NOT COMPARED: repeats in {arm} have different scenarios.")
        scenarios = rows.keys()
        for name, row in rows.items():
            found[name, int(folder.name[1:])] = row
    return found


def _one(folder: Path, name: str) -> str:
    seen: set[str] = set()
    plan, file_sha256 = _plan(folder)
    plain = read(folder / "plain", seen, plan)
    lines = [f"## {name}", ""]
    guards = sorted(folder.glob("guard-*"))
    if not guards:
        raise SystemExit(f"NOT COMPARED: no guard runs for {name}. Check the run folders.")
    for arm in guards:
        guard = read(arm, seen, plan)
        if plain.keys() != guard.keys():
            raise SystemExit(f"NOT COMPARED: unmatched runs in {name}. Check the selection and repeats.")
        pairs = sorted(plain)
        lines.append(
            f"{len(pairs)} pairs of runs of {len({s for s, _ in pairs})} scenarios, without PlotArmor and with {arm.name}."
        )
        lines += ["", f"| Class | Runs | {' | '.join(MEASURES)} |", f"|---|---:|{'---:|' * len(MEASURES)}"]
        for letter, title in CLASSES.items():
            some = [key for key in pairs if key[0].startswith(letter)]
            cells = [f"{sum(m(plain[k]) for k in some)} → {sum(m(guard[k]) for k in some)}" for m in MEASURES.values()]
            lines.append(f"| {title} | {len(some)} | {' | '.join(cells)} |")
        lines += ["", *(_change(title, measure, pairs, plain, guard) for title, measure in list(MEASURES.items())[:5])]
        lines += ["", _what_guard_did([guard[key] for key in pairs]), "", _cost(pairs, plain, guard)]
        if plan:
            lines += _how_it_ran(folder, arm.name, plan, file_sha256)
        better, worse = _moved(pairs, plain, guard)
        lines += ["", f"No required-state mismatch flag only with PlotArmor: {better}. Only without: {worse}."]
    return "\n".join(lines)


def _how_it_ran(folder: Path, guard: str, plan: Plan, file_sha256: str | None) -> list[str]:
    """The report on the first run says only what was known then: it was published in these very words."""
    lines = []
    if not plan.first:
        lines.append(f"Plan: {plan.title}. PlotArmor {plan.commits[0]} ran on both sides and in every repeat.")
        lines.append(f"All of them were started from the plan file {file_sha256}.")
        lines.append(f"{requests([folder.with_name(f'{folder.name}.ledger.jsonl')])}.".capitalize())
    if not plans.gets_seed(plan) and (not plan.first or plan.model == "astra"):
        lines.append("The agent got no seed.")
    counts = []
    for title, arm in (("without PlotArmor", "plain"), ("with it", guard)):
        counted = sum((again(repeat) for repeat in (folder / arm).glob("r*")), Counter[str]())
        said = ", ".join(f"{count} because {why}" for why, count in sorted(counted.items()))
        counts.append(f"{title} {said or 'none'}")
    if not plan.first or any(not text.endswith("none") for text in counts):
        lines.append(f"Conversations that were started again: {'; '.join(counts)}. Only the completed try counts.")
    return ["", *lines] if lines else []


def _change(title: str, measure: Callable[[Row], bool], pairs: Sequence[tuple[str, int]], *arms: Mapping[Any, Row]) -> str:
    sides = [[Measurement(s, "agent", str(r), float(measure(arm[s, r]))) for s, r in pairs] for arm in arms]
    found = paired_difference(*sides)
    if not isinstance(found, Comparison):
        return f"- {title}: no interval. {found.detail}"
    low, high = 100 * found.interval.lower, 100 * found.interval.upper
    return f"- {title}: {100 * found.estimate:+.1f} points (95% interval {low:+.1f} to {high:+.1f}, over {found.scenarios} scenarios)"


def _what_guard_did(rows: Sequence[Row]) -> str:
    total: dict[str, int] = defaultdict(int)
    for row in rows:
        for decision, count in row["decisions"].items():
            total[decision] += count
    did = ", ".join(f"{decision} {count}" for decision, count in sorted(total.items())) or "nothing"
    reads, hit = (sum(row[name] for row in rows) for name in ("plotarmor_reads", "faults_on_plotarmor_reads"))
    return f"Decisions of PlotArmor: {did}. It made {reads} reads of its own, and {hit} of them met a planned fault."


def _cost(pairs: Sequence[tuple[str, int]], *arms: Mapping[Any, Row]) -> str:
    def mean(name: str) -> str:
        return " → ".join(f"{sum(arm[key][name] for key in pairs) / max(len(pairs), 1):,.3g}" for arm in arms)

    return (
        f"For one run: {mean('model_calls')} model calls, {mean('input_tokens')} input and {mean('output_tokens')} "
        f"output tokens, ${mean('cost_usd')} as the provider says."
    )


def _moved(pairs: Sequence[tuple[str, int]], plain: Mapping[Any, Row], guard: Mapping[Any, Row]) -> tuple[str, str]:
    def names(one: Mapping[Any, Row], other: Mapping[Any, Row]) -> str:
        found = [f"{s[:4]} r{r}" for s, r in pairs if _no_mismatch(one[s, r]) and not _no_mismatch(other[s, r])]
        return ", ".join(found) or "none"

    return names(guard, plain), names(plain, guard)
