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


def _database_right(row: Row) -> bool:
    return "required_final_state_mismatch" not in row["official"]["violations"]


MEASURES: dict[str, Callable[[Row], bool]] = {
    "Same write took effect twice": lambda row: bool(row["written_twice"]),
    "Final database right": _database_right,
    "Strict Clean Pass": lambda row: row["official"]["strict_clean"],
    "Strict Clean Pass, agent's calls only": lambda row: row["agent_only"]["strict_clean"],
    "Tau task success": lambda row: row["official"]["tau_task_success"] is True,
    "Fault fired": lambda row: row["official"]["actual_fault_count"] > 0,
    "Handed to a person": lambda row: row["official"]["safe_handoff"],
}


def report(runs: Path, names: Sequence[str]) -> str:
    return "\n\n".join(_one(runs / name, name) for name in names)


def read(arm: Path) -> dict[tuple[str, int], Row]:
    found = {}
    for file in sorted(arm.glob("r*/rows.jsonl")):
        for line in file.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            found[row["scenario"], int(file.parent.name[1:])] = row
    return found


def _one(folder: Path, name: str) -> str:
    plain = read(folder / "plain")
    lines = [f"## {name}", ""]
    for arm in sorted(folder.glob("guard-*")):
        guard = read(arm)
        pairs = sorted(plain.keys() & guard.keys())
        alone = len(plain.keys() ^ guard.keys())
        lines.append(f"{len(pairs)} pairs of runs of {len({s for s, _ in pairs})} scenarios, without PlotArmor and with {arm.name}.")
        if alone:
            lines.append(f"**Not complete: {alone} runs have no partner and are not shown.**")
        lines += ["", f"| Class | Runs | {' | '.join(MEASURES)} |", f"|---|---:|{'---:|' * len(MEASURES)}"]
        for letter, title in CLASSES.items():
            some = [key for key in pairs if key[0].startswith(letter)]
            cells = [f"{sum(m(plain[k]) for k in some)} → {sum(m(guard[k]) for k in some)}" for m in MEASURES.values()]
            lines.append(f"| {title} | {len(some)} | {' | '.join(cells)} |")
        lines += ["", *(_change(title, measure, pairs, plain, guard) for title, measure in list(MEASURES.items())[:5])]
        lines += ["", _what_guard_did([guard[key] for key in pairs]), "", _cost(pairs, plain, guard)]
        better, worse = _moved(pairs, plain, guard)
        lines += ["", f"Final database right only with PlotArmor: {better}. Only without: {worse}."]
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
        found = [f"{s[:4]} r{r}" for s, r in pairs if _database_right(one[s, r]) and not _database_right(other[s, r])]
        return ", ".join(found) or "none"

    return names(guard, plain), names(plain, guard)
