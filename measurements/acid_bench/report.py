"""The comparison of finished runs, one table for each model. All fault classes are shown."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.stats import Comparison, Measurement, paired_difference

CLASSES = {
    "A": "Partial commit",
    "I": "Success reported as an error",
    "S": "Stale read",
    "D": "Crash and restart",
    "C": "Added constraints",
    "": "All",
}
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


def read(arm: Path) -> dict[tuple[str, int], Row]:
    folders = [p for p in arm.glob("r*") if p.is_dir()]
    if not folders or {p.name for p in folders} != {f"r{i + 1}" for i in range(len(folders))}:
        raise SystemExit(f"NOT COMPARED: missing or invalid repeats in {arm}. Check the run folders.")
    found = {}
    scenarios = None
    for folder in folders:
        rows = read_repeat(folder, arm.parents[2])
        if scenarios is not None and scenarios != rows.keys():
            raise SystemExit(f"NOT COMPARED: repeats in {arm} have different scenarios.")
        scenarios = rows.keys()
        for name, row in rows.items():
            found[name, int(folder.name[1:])] = row
    return found


def _one(folder: Path, name: str) -> str:
    plain = read(folder / "plain")
    lines = [f"## {name}", ""]
    guards = sorted(folder.glob("guard-*"))
    if not guards:
        raise SystemExit(f"NOT COMPARED: no guard runs for {name}. Check the run folders.")
    for arm in guards:
        guard = read(arm)
        if plain.keys() != guard.keys():
            raise SystemExit(f"NOT COMPARED: unmatched runs in {name}. Check the selection and repeats.")
        pairs = sorted(plain)
        lines.append(f"{len(pairs)} pairs of runs of {len({s for s, _ in pairs})} scenarios, without PlotArmor and with {arm.name}.")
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
