"""The comparison of finished runs, one table for each model. All fault classes are shown."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from measurements.acid_bench.agents import HABITS
from measurements.acid_bench.grade import labels
from plotarmor.stats import Comparison, Measurement, paired_difference

CLASSES = {
    "A": "Partial commit",
    "I": "Success reported as an error",
    "S": "Stale read",
    "D": "Crash and restart",
    "C": "Added constraints",
    "": "All",
}
LIVE_COMMITS = {"deepseek-1214": "c85d023", "astra": "e7b7841"}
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


def report(runs: Path, names: Sequence[str]) -> str:
    return "\n\n".join(_one(runs / name, name) for name in names)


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


def _verify_repeat(folder: Path, rows: Mapping[str, Row], seen: set[str]) -> None:
    arm = folder.parent.name
    name = folder.parent.parent.name
    run_id = f"{name}-{arm}-{folder.name}"
    settings = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
    (model,) = json.loads((folder / "models.json").read_text(encoding="utf-8"))
    metadata = model["metadata"]["plotarmor"]
    if settings["name"] != run_id or metadata["guard"] is not (arm != "plain") or arm not in ("plain", "guard-v1"):
        raise ValueError("wrong trial or guard")
    if name.removesuffix("-try") in {f"scripted-{habit}" for habit in HABITS}:
        if model["name"] != "scripted" or metadata["sent_by_relay"]["model"] != "scripted":
            raise ValueError("wrong scripted model")
        return
    if name not in LIVE_COMMITS or settings["scenarios"] is not None:
        raise ValueError("no full live plan for this selection")
    spec = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))[name]
    provider = "openai" if spec["route"] == "responses" else "openrouter"
    if (
        model["name"] != spec["model"]
        or model["provider"] != provider
        or metadata["sent_by_relay"] != spec
        or model["user_model"] != "scripted-user"
    ):
        raise ValueError("wrong live model or provider settings")
    if (
        metadata["commit"] != LIVE_COMMITS[name]
        or metadata["declarations"] != 1
        or metadata["declarations_sha256"] != ("148e8cdecdf1bfc7da7a009fffe85abf23a66163d73bafa6372cc5a9ed5b23cd")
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
            if labels(grade) != rows[scenario][kind]:
                raise ValueError("summary differs from recorded grade")
    for scenario, row in rows.items():
        (path,) = (folder / "logs").glob(f"*/{scenario}/tool-calling-*.json")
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


def read(arm: Path, seen: set[str]) -> dict[tuple[str, int], Row]:
    folders = [p for p in arm.glob("r*") if p.is_dir()]
    repeats = 3 if arm.parent.name in LIVE_COMMITS else 1
    if {p.name for p in folders} != {f"r{i + 1}" for i in range(repeats)}:
        raise SystemExit(f"NOT COMPARED: missing or invalid repeats in {arm}. Check the run folders.")
    found = {}
    scenarios = None
    for folder in folders:
        rows = read_repeat(folder, arm.parents[2])
        try:
            _verify_repeat(folder, rows, seen)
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
    plain = read(folder / "plain", seen)
    lines = [f"## {name}", ""]
    guards = sorted(folder.glob("guard-*"))
    if not guards:
        raise SystemExit(f"NOT COMPARED: no guard runs for {name}. Check the run folders.")
    for arm in guards:
        guard = read(arm, seen)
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
        better, worse = _moved(pairs, plain, guard)
        lines += ["", f"No required-state mismatch flag only with PlotArmor: {better}. Only without: {worse}."]
    return "\n".join(lines)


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
