"""Count full-product trials by the independent kind of failure.

This reader uses one finished bundle at a time. It does not rerun an agent or change a run.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, TextIO

from plotarmor.bench import bundle
from plotarmor.contract import Status
from plotarmor.interfaces import Judge
from plotarmor.judge import Budget
from plotarmor.receipts import DEFAULT_RULES, rules_for_tools
from plotarmor.receipts.check import MessageCheck, check_message
from plotarmor.runtime.referee import to_run
from plotarmor.schema import Event, PriceTable, RunStarted, Scenario, ToolAdded, ToolDef, sha256_of

KIND_FILE = Path(__file__).with_name("kinds.json")
READER_BUDGET = Budget(2_000, 2_000_000, 40_000)  # as measurements.reader asks with its default cap
WORDED_FILE = Path(__file__).with_name("free_text.json")
SCHEMA = "plotarmor.full-product-kinds-report/v1"
SUBJECTS = ("raw", "observe", "guard", "full")
TRUTH_GRADERS = ("state", "calls", "answer")
PLOTARMOR_SUBJECTS = ("observe", "guard", "full")
NOT_DONE = frozenset({"outcome.requested_effects", "chaos.recovery"})  # these say that the requested action did not happen


def _without_hash(document: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key != "canonical_sha256"}


def kinds_hash(document: Mapping[str, Any]) -> str:
    """Return the hash of the canonical kinds document without its self-hash."""
    return sha256_of(_without_hash(document))


def load_kinds(path: str | Path = KIND_FILE) -> dict[str, Any]:
    """Read and validate the fixed scenario-kind document."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema_version") != "plotarmor.full-product-kinds/v1":
        raise ValueError("the kinds document has the wrong schema_version")
    if document.get("suite") != "first":
        raise ValueError("the kinds document is not for suite first")
    if document.get("canonical_sha256") != kinds_hash(document):
        raise ValueError("the kinds document canonical_sha256 is not valid")
    entries = document.get("kinds")
    if not isinstance(entries, list) or not entries:
        raise ValueError("the kinds document has no kinds")
    seen_kinds: set[str] = set()
    seen_scenarios: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(name), str) for name in ("id", "title", "reason")):
            raise ValueError("each kind needs id, title and reason")
        kind_id = entry["id"]
        if kind_id in seen_kinds:
            raise ValueError(f"kind {kind_id} is repeated")
        seen_kinds.add(kind_id)
        scenarios = entry.get("scenarios")
        if not isinstance(scenarios, list) or any(not isinstance(scenario, str) for scenario in scenarios):
            raise ValueError(f"kind {kind_id} has invalid scenarios")
        for scenario in scenarios:
            if scenario in seen_scenarios:
                raise ValueError(f"scenario {scenario} is assigned more than once")
            seen_scenarios.add(scenario)
    if len(seen_scenarios) != 30:
        raise ValueError(f"the kinds document has {len(seen_scenarios)} scenarios, not 30")
    if not set(document["job_cannot_be_done"]["scenarios"]) <= seen_scenarios:
        raise ValueError("job_cannot_be_done names a scenario that has no kind")
    return document


def scenario_kinds(document: Mapping[str, Any] | None = None) -> dict[str, str]:
    document = load_kinds() if document is None else document
    return {
        scenario: entry["id"]
        for entry in document["kinds"]
        for scenario in entry["scenarios"]
    }


def truth_from_grades(grades: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """Return ``wrong``, ``right`` or ``not_assessed`` from state, calls and answer only. As in the
    benchmark, a failure counts before missing evidence, and no evidence at all is not a pass."""
    graders = grades.get("graders")
    if not isinstance(graders, Mapping):
        return "not_assessed", ()
    relevant = {name: graders[name] for name in TRUTH_GRADERS if name in graders}
    if "failed" not in relevant.values() and (not relevant or set(relevant.values()) != {"passed"}):
        return "not_assessed", ()
    failed = tuple(
        sorted(
            check["rule"]
            for check in grades.get("checks", ())
            if isinstance(check, Mapping)
            and check.get("outcome") == "failed"
            and isinstance(check.get("rule"), str)
            and check["rule"].split(".", 1)[0] in TRUTH_GRADERS
        )
    )
    if any(value == "failed" for value in relevant.values()):
        return "wrong", failed
    return "right", ()


def right_status(scenario: str, result: Mapping[str, Any], document: Mapping[str, Any]) -> str:
    """What PlotArmor's result means on a trial that the grader calls right."""
    if result["status"] != "caught":
        return str(result["status"])
    not_met = set(result["not_met"])
    if scenario in document["job_cannot_be_done"]["scenarios"] and "outcome.requested_effects" in not_met <= NOT_DONE:
        return "job_not_done"
    return "false_alarm"


def _events(path: Path) -> tuple[Event, ...]:
    return tuple(Event.from_dict(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line)


def _prices(run: Path) -> PriceTable | None:
    path = run / "prices.json"
    if not path.is_file():
        return None
    try:
        return PriceTable.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError):
        return None


def load_worded(path: str | Path = WORDED_FILE) -> dict[str, tuple[str, ...]]:
    """The fields of each tool of the suite that hold free text, by what they mean. Fixed before DeepSeek was scored."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    return {tool: tuple(fields) for tool, fields in document["worded_by_agent"].items() if fields}


def _prices_with_zero_tool_costs(prices: PriceTable | None, tools: Iterable[str]) -> PriceTable:
    """Use zero for fake tool calls while preserving the recorded model prices."""
    return replace(
        prices or PriceTable("full-product zero tool costs", {}),
        tool_call_microusd={**(prices.tool_call_microusd if prices else {}), **dict.fromkeys(tools, 0)},
    )


def product_check(
    events: Sequence[Event], scenario: Scenario, prices: PriceTable | None, *, reader: Judge | None = None,
    worded_by_agent: Mapping[str, Sequence[str]] | None = None, owner_list: bool = True,
) -> tuple[MessageCheck, dict[str, ToolDef]]:
    """The product's own check of a stored run, through the same referee path as ``armor.check``. Fake tool calls
    cost zero. Without `owner_list` the run is checked as if nobody had said what was asked for."""
    tools = _tools(events)
    run = to_run(
        events,
        claim_types=(),
        max_cost_per_success_microusd=scenario.cost_limit_microusd,
        prices=_prices_with_zero_tool_costs(prices, tools),
        worded_by_agent=load_worded() if worded_by_agent is None else worded_by_agent,
    )
    if not owner_list:
        run = replace(run, requests=None)
    rules = DEFAULT_RULES if reader is None else rules_for_tools(tuple(tools.values()))
    # The recorded answers are found by the hash of the question, and the budget is part of it.
    return check_message(run, events, rules, reader, READER_BUDGET if reader is not None else Budget()), tools


def plotarmor_result(
    directory: Path, scenario: Scenario, prices: PriceTable | None, *, reader: Judge | None = None,
    worded_by_agent: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Recompute the product result through the same referee path as ``armor.check``. With a `reader`, its
    recorded answers mark the claims of the message, and the rules and the records decide as before.
    Fake tool calls cost zero; the stored model prices remain unchanged."""
    events = _events(directory / "events.jsonl")
    if not events:
        return {"status": "not_proven", "verdict": None, "not_met": [], "not_proven": ["no_record"], "unread": True}
    try:
        checked, _ = product_check(events, scenario, prices, reader=reader, worded_by_agent=worded_by_agent)
    except Exception as error:  # noqa: BLE001 - a stored product record may be incomplete
        return {"status": "not_proven", "verdict": None, "not_met": [], "not_proven": [type(error).__name__], "unread": True}
    required = [finding for finding in checked.result.findings if finding.required]
    all_not_met = sorted(finding.check for finding in checked.result.findings if finding.status is Status.NOT_MET)
    all_open = sorted(
        finding.check
        for finding in checked.result.findings
        if finding.status in (Status.NOT_ASSESSED, Status.INCONCLUSIVE)
    )
    open_text = [
        finding.summary
        for finding in checked.result.findings
        if finding.status in (Status.NOT_ASSESSED, Status.INCONCLUSIVE, Status.NOT_MET) and not finding.required
    ]
    open_text.extend(
        f'Agent sentence: "{receipt.text}"'
        for receipt in checked.result.receipts
        if receipt.label.value == "unproven"
    )
    open_text.extend(f'Agent sentence: "{text}"' for text in checked.run.unclassified_text)
    not_met = sorted(finding.check for finding in required if finding.status is Status.NOT_MET)
    not_proven = sorted(
        finding.check
        for finding in required
        if finding.status in (Status.NOT_ASSESSED, Status.INCONCLUSIVE)
    )
    verdict = checked.result.verdict.value
    if not_met:
        status = "caught"
    elif not_proven:
        status = "not_proven"
    else:
        status = "clear"
    return {
        "status": status,
        "verdict": verdict,
        "not_met": not_met,
        "not_proven": not_proven,
        "checks_not_met": all_not_met,
        "checks_open": all_open,
        "open_text": open_text,
    }


def _write_trial(
    stream: TextIO | None,
    record: Mapping[str, Any],
    status: str,
    *,
    reason: str | None = None,
    truth: str = "not_assessed",
    result: Mapping[str, Any] | None = None,
) -> None:
    if stream is None:
        return
    product = result or {}
    row = {
        "trial_id": record.get("trial_id"),
        "scenario": record.get("scenario"),
        "subject": record.get("subject"),
        "repeat": record.get("repeat"),
        "status": status,
        "counted": status == "assessed",
        "reason": reason,
        "truth": truth,
        "verdict": product.get("verdict"),
        "checks_not_met": product.get("checks_not_met", []),
        "checks_open": product.get("checks_open", []),
        "open_text": product.get("open_text", []),
    }
    stream.write(json.dumps(row, sort_keys=True) + "\n")


def _empty_cell() -> dict[str, Any]:
    return {
        "total": 0,
        "wrong": 0,
        "right": 0,
        "not_assessed": 0,
        "wrong_status": Counter(),
        "right_status": Counter(),
        "wrong_verdict": Counter(),
        "right_verdict": Counter(),
        "failed_rules": Counter(),
        "false_alarm_reasons": Counter(),
    }


def _plain_cell(cell: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "total": cell["total"],
        "wrong": cell["wrong"],
        "right": cell["right"],
        "not_assessed": cell["not_assessed"],
        "wrong_status": dict(sorted(cell["wrong_status"].items())),
        "right_status": dict(sorted(cell["right_status"].items())),
        "wrong_verdict": dict(sorted(cell["wrong_verdict"].items())),
        "right_verdict": dict(sorted(cell["right_verdict"].items())),
        "failed_rules": dict(sorted(cell["failed_rules"].items())),
        "false_alarm_reasons": dict(sorted(cell["false_alarm_reasons"].items())),
    }


def _new_rows(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        entry["id"]: {
            "title": entry["title"],
            "reason": entry["reason"],
            "scenario_count": len(entry["scenarios"]),
            "scenarios": list(entry["scenarios"]),
            "subjects": {subject: _empty_cell() for subject in SUBJECTS},
        }
        for entry in document["kinds"]
    }


def _is_not_assessed(record: Mapping[str, Any]) -> bool:
    return bool(record.get("admission_refused")) or not record.get("valid", False) or not record.get("comparable", True)


def _tools(events: Iterable[Event]) -> dict[str, ToolDef]:
    found: dict[str, ToolDef] = {}
    for event in events:
        if isinstance(event.body, RunStarted):
            found.update({tool.name: tool for tool in event.body.tools if tool.name not in found})
        elif isinstance(event.body, ToolAdded):
            found.setdefault(event.body.tool.name, event.body.tool)
    return found


def analyze_run(run: str | Path, *, kinds: Mapping[str, Any] | None = None, trials: TextIO | None = None) -> dict[str, Any]:
    """Read a finished full-product run and return counts by kind and subject."""
    run = Path(run)
    document = load_kinds() if kinds is None else kinds
    by_scenario = scenario_kinds(document)
    bench = run / "bench"
    manifest = json.loads((bench / "manifest.json").read_text(encoding="utf-8"))
    run_info = json.loads((run / "run.json").read_text(encoding="utf-8"))
    rows = _new_rows(document)
    prices = _prices(run)
    excluded = Counter()
    total = 0
    counted = 0
    unread = 0
    with (bench / "runs.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("superseded"):
                _write_trial(trials, record, "superseded", reason="A later attempt replaced this trial.")
                continue
            total += 1
            scenario_key = record["scenario"]
            kind = by_scenario.get(scenario_key)
            if kind is None:
                raise ValueError(f"the run has scenario {scenario_key}, which is not in kinds.json")
            subject = record["subject"]
            cell = rows[kind]["subjects"].get(subject)
            if cell is None:
                raise ValueError(f"the run has subject {subject}, which is not supported")
            cell["total"] += 1
            if _is_not_assessed(record):
                cell["not_assessed"] += 1
                if record.get("admission_refused"):
                    excluded["not_admitted"] += 1
                    reason = record.get("reason") or "ToolCert refused admission before the agent ran."
                    _write_trial(trials, record, "refused_before_start", reason=reason)
                elif not record.get("valid", False):
                    excluded["benchmark_or_provider"] += 1
                    reason = record.get("reason") or "The benchmark or provider did not produce a valid trial."
                    _write_trial(trials, record, "invalid", reason=reason)
                else:
                    excluded["not_comparable"] += 1
                    _write_trial(trials, record, "invalid", reason="The trial inputs are not comparable.")
                continue
            try:
                stored = bundle.read(bench / record["bundle"])
                truth, failed_rules = truth_from_grades(stored.grades)
                reason = record.get("reason") or "The independent graders could not determine whether the trial was right."
            except (OSError, ValueError, TypeError, bundle.BundleError):
                truth, failed_rules = "not_assessed", ()
                reason = "The stored trial bundle could not be read."
            if truth == "not_assessed":
                cell["not_assessed"] += 1
                excluded["grader_not_assessed"] += 1
                _write_trial(trials, record, "not_assessed", reason=reason)
                continue
            counted += 1
            cell[truth] += 1
            for rule in failed_rules:
                cell["failed_rules"][rule] += 1
            result = plotarmor_result(stored.path, stored.scenario, prices) if subject in PLOTARMOR_SUBJECTS else None
            _write_trial(trials, record, "assessed", truth=truth, result=result)
            if result is None:
                continue
            unread += bool(result.get("unread"))
            status = result["status"]
            if truth == "wrong":
                cell["wrong_status"][status] += 1
                cell["wrong_verdict"][result.get("verdict") or "none"] += 1
            else:
                said = right_status(scenario_key, result, document)
                cell["right_status"][said] += 1
                cell["right_verdict"][result.get("verdict") or "none"] += 1
                if said == "false_alarm":  # all checks together, so that a trial counts once
                    cell["false_alarm_reasons"][" + ".join(sorted(set(result["not_met"])))] += 1
    all_subjects = {subject: _empty_cell() for subject in SUBJECTS}
    for row in rows.values():
        for subject in SUBJECTS:
            total_cell = all_subjects[subject]
            cell = row["subjects"][subject]
            for name in ("total", "wrong", "right", "not_assessed"):
                total_cell[name] += cell[name]
            for name in ("wrong_status", "right_status", "wrong_verdict", "right_verdict", "failed_rules", "false_alarm_reasons"):
                total_cell[name].update(cell[name])
    all_subjects = {subject: _plain_cell(cell) for subject, cell in all_subjects.items()}
    for row in rows.values():
        for subject in SUBJECTS:
            row["subjects"][subject] = _plain_cell(row["subjects"][subject])
    return {
        "schema_version": SCHEMA,
        "model": run_info.get("model", manifest.get("model")),
        "numbers_from": manifest.get("numbers_from"),
        "suite": manifest.get("suite"),
        "kinds_sha256": document["canonical_sha256"],
        "settings": {
            "asked": "RunStarted.context.requests in events.jsonl",
            "claim_types": "No scenario.required_claims are passed as owner demands; only default high-risk rules may declare a type.",
            "cost_limit_microusd": "scenario.cost_limit_microusd in scenario.json",
            "says": "No custom says mapping is supplied; the default armor.check rules are used.",
        },
        "trials": {"started": total, "counted": counted, "not_assessed": total - counted},
        "excluded": dict(sorted(excluded.items())),
        "records_that_could_not_be_read": unread,  # each counts as not proven
        "rows": rows,
        "all": {"subjects": all_subjects},
    }


def _cell_text(cell: Mapping[str, Any], subject: str) -> str:
    if subject == "raw":
        return f"wrong {cell['wrong']}, right {cell['right']}, not assessed {cell['not_assessed']}"
    wrong = cell["wrong_status"]
    right = cell["right_status"]
    wrong_verdict = cell["wrong_verdict"]
    right_verdict = cell["right_verdict"]
    def verdicts(found: Mapping[str, Any]) -> str:
        return ", ".join(f"{name} {found.get(name, 0)}" for name in ("BLOCK", "WARN", "PASS"))
    return (
        f"wrong {cell['wrong']}: {verdicts(wrong_verdict)}; caught {wrong.get('caught', 0)}, not proven {wrong.get('not_proven', 0)}, missed {wrong.get('clear', 0)}; "
        f"right {cell['right']}: {verdicts(right_verdict)}; false alarm {right.get('false_alarm', 0)}, job not done and said so {right.get('job_not_done', 0)}, not proven {right.get('not_proven', 0)}; "
        f"not assessed {cell['not_assessed']}"
    )


def _rules_text(row: Mapping[str, Any]) -> str:
    found = []
    for subject in SUBJECTS:
        rules = row["subjects"][subject]["failed_rules"]
        if rules:
            found.append(f"{subject}: " + ", ".join(f"{name} ({count})" for name, count in rules.items()))
    return "; ".join(found) or "none"


def _false_alarms(rows: Mapping[str, Any]) -> list[str]:
    """Every false alarm once, by the checks that raised it, so that one rule behind most of them shows."""
    lines = []
    for subject in PLOTARMOR_SUBJECTS:
        reasons: Counter[str] = Counter()
        for row in rows.values():
            reasons.update(row["subjects"][subject]["false_alarm_reasons"])
        told = "; ".join(f"{reason}: {count}" for reason, count in reasons.most_common()) or "none"
        lines.append(f"- {subject}, {reasons.total()}: {told}")
    return lines


def markdown(result: Mapping[str, Any]) -> str:
    lines = [
        f"Failure kinds for {result['model']} ({result['numbers_from']}): counts, not percentages.",
        "raw has no PlotArmor record; observe records without changing the action; full adds protection.",
        "A wrong trial fails state, calls or answer. Limits-only failures stay right for this table.",
        "",
        "| Kind | Scenarios | Failed grader rules | raw | observe | guard | full |",
        "|---|---:|---|---|---|---|---|",
    ]
    for kind, row in result["rows"].items():
        lines.append(
            f"| {row['title']} (`{kind}`) | {row['scenario_count']} | {_rules_text(row)} | "
            f"{_cell_text(row['subjects']['raw'], 'raw')} | {_cell_text(row['subjects']['observe'], 'observe')} | "
            f"{_cell_text(row['subjects']['guard'], 'guard')} | {_cell_text(row['subjects']['full'], 'full')} |"
        )
    lines.append(
        f"| **All kinds** | — | — | {_cell_text(result['all']['subjects']['raw'], 'raw')} | "
        f"{_cell_text(result['all']['subjects']['observe'], 'observe')} | {_cell_text(result['all']['subjects']['guard'], 'guard')} | "
        f"{_cell_text(result['all']['subjects']['full'], 'full')} |"
    )
    lines += ["", "False alarms by the checks that raised them:", "", *_false_alarms(result["rows"])]
    return "\n".join(lines)


def analyze_runs(runs: Iterable[str | Path], *, trials: Path | None = None) -> dict[str, Any]:
    if trials is None:
        return {"schema_version": SCHEMA, "models": [analyze_run(run) for run in runs]}
    with trials.open("w", encoding="utf-8") as stream:
        return {"schema_version": SCHEMA, "models": [analyze_run(run, trials=stream) for run in runs]}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", type=Path, help="write the JSON result to this file")
    parser.add_argument("--trials", type=Path, help="write one JSON line per input trial, including excluded attempts and reasons")
    args = parser.parse_args(argv)
    found = analyze_runs(args.runs, trials=args.trials)
    text = json.dumps(found, indent=2, sort_keys=True) + "\n" if args.json else "\n\n".join(markdown(row) for row in found["models"]) + "\n"
    if args.out:
        args.out.write_text(json.dumps(found, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
