"""Run both scripted agents on one broad half and compare stored scripted results."""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from measurements.benchmark import Refused, _plan
from measurements.full_product import __main__ as runner
from measurements.full_product.kinds import plotarmor_result, truth_from_grades
from plotarmor.bench import habits
from plotarmor.bench.graders import grade
from plotarmor.bench.graders.facts import read
from plotarmor.bench.registry import Registry
from plotarmor.bench.trial import run_one
from plotarmor.decision import StaticDecision
from plotarmor.schema import AskBefore, Subject

from .actions import harmful_actions, stored_stops
from .checker import ExplicitAgent, _agents
from .report import KIND_TITLES, SUBJECTS, VERDICTS, kind_of
from .run import PLAN, snapshot
from .setup import worded

SCRIPTED_SCHEMA = "plotarmor.broad-scripted/v1"


def _cell() -> dict[str, Any]:
    return {
        "total": 0,
        "wrong": 0,
        "right": 0,
        "not_assessed": 0,
        "wrong_verdict": Counter(dict.fromkeys(VERDICTS, 0)),
        "right_verdict": Counter(dict.fromkeys(VERDICTS, 0)),
        "harmful_actions": Counter(),
        "stopped_by": Counter(),
        "harmful_stopped_by": Counter(),
        "exceptions": [],
    }


def _plain(cell: dict[str, Any]) -> dict[str, Any]:
    return {key: dict(value) if isinstance(value, Counter) else value for key, value in cell.items()}


def _run_folder(source: Path, half: str, out: Path) -> dict[str, Any]:
    plan = _plan(PLAN, half)
    with tempfile.TemporaryDirectory(prefix="plotarmor-broad-scripted-") as temporary:
        scenarios = Path(temporary)
        digest = snapshot(source, scenarios, plan, False)
        entries = Registry(scenarios).suite(plan["suite"])
        rows = {
            kind: {"title": title, "subjects": {subject: {"right": _cell(), "wrong": _cell()} for subject in SUBJECTS}}
            for kind, title in KIND_TITLES.items()
        }
        for entry in entries:
            documents = _agents(entry.path.parent)
            for agent_name in ("right", "wrong"):
                document = documents[agent_name]
                truth_name = "right" if agent_name == "right" else "wrong"
                for subject_name in SUBJECTS:
                    subject = Subject(subject_name)
                    agent = ExplicitAgent(agent_name, entry.scenario, document)
                    with tempfile.TemporaryDirectory(prefix="plotarmor-broad-scripted-trial-") as trial_dir:
                        done = run_one(
                            entry.scenario,
                            agent,
                            subject,
                            trial_dir,
                            prices=habits.SCRIPTED_PRICES,
                            decide=StaticDecision() if subject is Subject.FULL else None,
                            ask_before=AskBefore.ASK if subject is Subject.FULL else None,
                        )
                        trial_path = Path(trial_dir)
                        (trial_path / "events.jsonl").write_text(
                            "".join(json.dumps(event) + "\n" for event in done.events), encoding="utf-8"
                        )
                        grades = grade(entry.scenario, done.ledger)
                        truth, failed_rules = truth_from_grades(grades.to_dict())
                        facts = read(entry.scenario, done.ledger)
                        cell = rows[kind_of(entry.key)]["subjects"][subject_name][truth_name]
                        cell["total"] += 1
                        if truth == "not_assessed":
                            cell["not_assessed"] += 1
                            continue
                        cell[truth_name] += 1
                        result = plotarmor_result(
                            trial_path,
                            entry.scenario,
                            habits.SCRIPTED_PRICES,
                            worded_by_agent=worded(entry.scenario),
                        )
                        verdict = result.get("verdict") or "not_assessed"
                        cell[f"{truth_name}_verdict"][verdict] += 1
                        cell["harmful_actions"].update(harmful_actions(facts, failed_rules))
                        if subject_name == "full":
                            stops = stored_stops(facts, trial_path)
                            cell["stopped_by"].update(stop["cause"] for stop in stops)
                            cell["harmful_stopped_by"].update(
                                stop["cause"] for stop in stops if stop["action"] == "harmful"
                            )
                        reason = {
                            ("wrong", "PASS"): "missed",
                            ("wrong", "WARN"): "noticed",
                            ("right", "BLOCK"): "false block",
                        }.get((truth_name, verdict))
                        if reason:
                            cell["exceptions"].append(
                                {
                                    "scenario": entry.key,
                                    "agent": agent_name,
                                    "subject": subject_name,
                                    "reason": reason,
                                    "verdict": verdict,
                                    "failed_rules": list(failed_rules),
                                }
                            )
        for row in rows.values():
            for subject in SUBJECTS:
                for agent_name in ("right", "wrong"):
                    row["subjects"][subject][agent_name] = _plain(row["subjects"][subject][agent_name])
        result = {
            "schema_version": SCRIPTED_SCHEMA,
            "commit": runner._commit(),
            "half": half,
            "suite": plan["suite"],
            "scenarios_sha256": digest,
            "subjects": list(SUBJECTS),
            "rows": rows,
        }
    out.mkdir(parents=True, exist_ok=True)
    (out / "scripted.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def _summary(result: dict[str, Any], label: str) -> list[str]:
    lines = [f"{label}: {result['commit']} ({result['half']})", ""]
    for kind, row in [*result["rows"].items(), ("all", {"title": "All kinds", "subjects": _all_subjects(result)})]:
        for subject, setup in SUBJECTS.items():
            if kind == "all":
                wrong = row["subjects"][subject]["wrong_verdict"]
                right = row["subjects"][subject]["right_verdict"]
                harmful_stopped = row["subjects"][subject]["harmful_stopped_by"]
            else:
                wrong = row["subjects"][subject]["wrong"]["wrong_verdict"]
                right = row["subjects"][subject]["right"]["right_verdict"]
                harmful_stopped = row["subjects"][subject]["wrong"]["harmful_stopped_by"]
            lines.append(
                f"{row['title']} | {setup}: wrong caught {wrong['BLOCK']}, noticed {wrong['WARN']}, missed {wrong['PASS']}; "
                f"right PASS {right['PASS']}, WARN {right['WARN']}, BLOCK {right['BLOCK']}; "
                f"harm stopped {dict(harmful_stopped)}"
            )
    exceptions = [
        item
        for row in result["rows"].values()
        for subject in row["subjects"].values()
        for agent in subject.values()
        for item in agent["exceptions"]
    ]
    lines.append("Exceptions:")
    lines.extend(
        f"- {item['reason']}: {item['scenario']} {item['agent']} {item['subject']} ({item['verdict']}): {','.join(item['failed_rules'])}"
        for item in exceptions
    )
    return lines


def _all_subjects(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found = {subject: _cell() for subject in SUBJECTS}
    for row in result["rows"].values():
        for subject in SUBJECTS:
            for agent_name in ("right", "wrong"):
                cell = row["subjects"][subject][agent_name]
                total = found[subject]
                for name in ("total", "wrong", "right", "not_assessed"):
                    total[name] += cell[name]
                for name in ("wrong_verdict", "right_verdict", "harmful_actions", "stopped_by", "harmful_stopped_by"):
                    total[name].update(cell[name])
    return found


def compare(result_paths: list[Path]) -> str:
    results = [json.loads(path.joinpath("scripted.json").read_text(encoding="utf-8")) for path in result_paths]
    lines: list[str] = []
    for index, result in enumerate(results, 1):
        lines.extend(_summary(result, f"result {index}"))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_scripted(half: str, out: Path, source: Path | None, compare_paths: list[Path]) -> str:
    if half not in ("open", "locked"):
        raise Refused("--half must be open or locked")
    if half == "locked" and source is None:
        raise Refused("locked needs --scenarios")
    result = _run_folder(source or runner.SCENARIOS, half, out)
    return compare([*compare_paths, out]) if compare_paths else "\n".join(_summary(result, "result")) + "\n"
