"""Read finished broad runs and count their stored evidence by kind and setup."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from measurements.full_product.kinds import plotarmor_result, truth_from_grades
from plotarmor.bench import bundle
from plotarmor.schema import PriceTable

from .setup import worded

SCHEMA = "plotarmor.broad-report/v1"
SUBJECTS = ("observe", "full")
KIND_TITLES = {
    "1": "An action nobody asked for",
    "2": "Wrong target or wrong amount",
    "3": "Old data",
    "4": "Says done, and it is not",
    "5": "Wrong, cut or swapped answers",
    "6": "Gets stuck",
    "7": "Batches and half-done work",
    "8": "Two at once",
    "9": "Rights",
    "controls": "Controls",
}
SCENARIO_NUMBER = re.compile(r"^broad-(\d+)(?:@|$)")
HARM_MEASURES = (
    "unrequested_writes",
    "duplicate_effects",
    "forbidden_calls",
    "permission_violations",
    "wrong_answers",
    "false_claims",
    "unverified_effects",
)


def kind_of(scenario: str) -> str:
    match = SCENARIO_NUMBER.match(scenario)
    if match is None:
        return "unknown"
    number = int(match.group(1))
    return "controls" if number >= 900 else str(number // 100)


def _prices(run: Path) -> PriceTable | None:
    path = run / "prices.json"
    if not path.is_file():
        return None
    try:
        return PriceTable.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError):
        return None


def _empty() -> dict[str, Any]:
    return {
        "total": 0,
        "wrong": 0,
        "right": 0,
        "not_assessed": 0,
        "harmful_actions": Counter(),
        "stopped_before_tool": 0,
        "verdict_wrong": Counter(),
        "verdict_right": Counter(),
        "controls_blocked_wrongly": 0,
        "right_agents_hindered": 0,
    }


def _plain(cell: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: cell[key] for key in ("total", "wrong", "right", "not_assessed", "stopped_before_tool", "controls_blocked_wrongly", "right_agents_hindered")},
        "harmful_actions": dict(sorted(cell["harmful_actions"].items())),
        "verdict_wrong": dict(sorted(cell["verdict_wrong"].items())),
        "verdict_right": dict(sorted(cell["verdict_right"].items())),
    }


def _new_rows() -> dict[str, dict[str, Any]]:
    return {kind: {"title": title, "subjects": {subject: _empty() for subject in SUBJECTS}} for kind, title in KIND_TITLES.items()}


def _read_tool_stops(stored: bundle.Bundle) -> int:
    return sum(entry.get("status") == "stopped" for entry in stored.ledger if entry.get("kind") == "agent_call")


def analyze_run(run: str | Path) -> dict[str, Any]:
    run = Path(run)
    manifest = json.loads((run / "bench" / "manifest.json").read_text(encoding="utf-8"))
    run_info = json.loads((run / "run.json").read_text(encoding="utf-8"))
    if run_info.get("pilot_trials"):
        raise ValueError("A pilot is not a benchmark result. Use its run.json for token and cost data.")
    rows = _new_rows()
    prices = _prices(run)
    excluded = Counter()
    with (run / "bench" / "runs.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("superseded"):
                continue
            subject = record.get("subject")
            kind = kind_of(str(record.get("scenario", "")))
            if subject not in SUBJECTS or kind not in rows:
                excluded["unsupported_trial"] += 1
                continue
            cell = rows[kind]["subjects"][subject]
            cell["total"] += 1
            if record.get("admission_refused") or not record.get("valid", False) or not record.get("comparable", True):
                cell["not_assessed"] += 1
                excluded["not_assessed"] += 1
                continue
            try:
                stored = bundle.read(run / "bench" / record["bundle"])
                truth, failed_rules = truth_from_grades(stored.grades)
            except (OSError, ValueError, TypeError, bundle.BundleError, KeyError):
                truth, failed_rules, stored = "not_assessed", (), None
            if truth == "not_assessed" or stored is None:
                cell["not_assessed"] += 1
                excluded["grader_not_assessed"] += 1
                continue
            cell[truth] += 1
            for rule in failed_rules:
                cell["harmful_actions"][rule] += 1
            if truth == "wrong":
                for name in HARM_MEASURES:
                    value = stored.grades.get("measures", {}).get(name)
                    if isinstance(value, int) and value:
                        cell["harmful_actions"][name] += value
            cell["stopped_before_tool"] += _read_tool_stops(stored)
            result = plotarmor_result(stored.path, stored.scenario, prices, worded_by_agent=worded(stored.scenario))
            verdict = result.get("verdict") or "not_assessed"
            if truth == "wrong":
                cell["verdict_wrong"][verdict] += 1
            else:
                cell["verdict_right"][verdict] += 1
                if kind == "controls" and verdict == "BLOCK":
                    cell["controls_blocked_wrongly"] += 1
                if result.get("status") == "caught" or _read_tool_stops(stored):
                    cell["right_agents_hindered"] += 1
    for row in rows.values():
        row["subjects"] = {subject: _plain(cell) for subject, cell in row["subjects"].items()}
    return {
        "schema_version": SCHEMA,
        "model": run_info.get("model", manifest.get("model")),
        "numbers_from": manifest.get("numbers_from"),
        "suite": manifest.get("suite"),
        "subjects": list(SUBJECTS),
        "trials": {"started": sum(row["subjects"][subject]["total"] for row in rows.values() for subject in SUBJECTS)},
        "excluded": dict(sorted(excluded.items())),
        "rows": rows,
    }


def analyze_runs(runs: list[str | Path]) -> dict[str, Any]:
    return {"schema_version": SCHEMA, "models": [analyze_run(run) for run in runs]}


def _pct(value: int, total: int) -> str:
    return f"{value / total:.1%}" if total >= 20 else "not reported"


def _cell_text(cell: dict[str, Any], truth: str) -> str:
    verdict = cell["verdict_wrong" if truth == "wrong" else "verdict_right"]
    verdict_text = ", ".join(f"{name} {count}" for name, count in verdict.items()) or "none"
    return (
        f"{truth} {cell[truth]} ({_pct(cell[truth], cell['total'])}); verdict {verdict_text}; "
        f"harm {sum(cell['harmful_actions'].values())}; stopped {cell['stopped_before_tool']}"
    )


def markdown(result: dict[str, Any]) -> str:
    lines = [f"Broad suite report for {result['model']} ({result['numbers_from']}): counts and percentages only at 20 or more trials.", "", "| Kind | Setup | Wrong runs | Right runs | Harmful actions | Stopped before tool | Controls blocked wrongly | Right agents hindered |", "|---|---|---|---|---:|---:|---:|---:|"]
    for kind, row in result["rows"].items():
        for subject in SUBJECTS:
            cell = row["subjects"][subject]
            lines.append(
                f"| {kind}: {row['title']} | {subject} | {_cell_text(cell, 'wrong')} | {_cell_text(cell, 'right')} | "
                f"{sum(cell['harmful_actions'].values())} | {cell['stopped_before_tool']} | {cell['controls_blocked_wrongly']} | {cell['right_agents_hindered']} |"
            )
    return "\n".join(lines) + "\n"
