"""Ask the decision model about the stored runs of a benchmark, and score them again with its answers.

    python -m measurements.decisions rehearse RUN --output DIR            a scripted service on this machine
    python -m measurements.decisions ask RUN --output DIR --max-usd 0.10  the paid questions; goes on after a stop
    python -m measurements.decisions score RUN --decisions DIR [--json]   the tables, without a call

RUN is the folder of a run of `first` or `broad`. Text and questions come from the product, so a stored answer is
found by its digest. Every run is asked twice: with the list of requests that the owner gave, and as if nobody had
given one. No grade is ever changed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from measurements.broad import setup as broad
from measurements.full_product import kinds
from plotarmor.bench import bundle
from plotarmor.contract import Finding, Status
from plotarmor.decision import (
    DECISION_SET_EVENING_1,
    DECISION_SET_EVENING_2,
    DecisionClient,
    DecisionFailed,
    DecisionRequest,
    DecisionResponse,
    GeminiDecision,
    RecordedDecision,
)
from plotarmor.decision_review import apply_decision, build_decision_request
from plotarmor.receipts.check import MessageCheck
from plotarmor.schema import Event, PriceTable, ToolDef

SUBJECTS = ("observe", "full")
SETS = (DECISION_SET_EVENING_1, DECISION_SET_EVENING_2)
COLUMNS = ("rules", "warn only", "may block")
RESULTS_DIR = Path(__file__).with_name("results")
PAGE = Path(__file__).parents[2] / "docs" / "verdict-numbers.md"
PAGE_MARK = "decisions"
EXCEPTION_WORDS = Path(__file__).with_name("exception_words.json")
CLOSED_TESTS = (
    "DeepSeek 1214 on first",
    "Gemini 3.5 Flash Lite on first",
    "Gemini 3.1 Flash Lite on first",
    "Gemini 3.5 and 3.1 Flash Lite on broad locked half",
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measurements.decisions", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("rehearse", "ask"):
        one = commands.add_parser(name)
        one.add_argument("run", type=Path)
        one.add_argument("--output", type=Path, required=True)
        one.add_argument("--jobs", type=int, default=6)
        one.add_argument("--set", choices=SETS, default=DECISION_SET_EVENING_2, dest="question_set")
        if name == "ask":
            one.add_argument("--max-usd", type=float, required=True)
    one = commands.add_parser("score")
    one.add_argument("run", type=Path)
    one.add_argument("--decisions", type=Path, required=True)
    one.add_argument("--set", choices=SETS, default=DECISION_SET_EVENING_2, dest="question_set")
    one.add_argument("--truth", type=Path, help="what two blind readers said, from measurements.blind join")
    one.add_argument("--json", action="store_true")
    one = commands.add_parser("store")
    one.add_argument("run", type=Path)
    one.add_argument("--decisions", type=Path, required=True)
    one.add_argument("--set", choices=SETS, default=DECISION_SET_EVENING_2, dest="question_set")
    one.add_argument("--name", required=True)
    one.add_argument("--kind", choices=("development", "test"), required=True)
    one.add_argument("--truth", type=Path, help="truth file from measurements.blind join")
    one = commands.add_parser("page")
    one.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "score":
        found = score(args.run, args.decisions, args.question_set, args.truth)
        print(json.dumps(found, indent=1, ensure_ascii=False) if args.json else table(found))
        return 0
    if args.command == "store":
        try:
            found = store(args.run, args.decisions, args.question_set, args.name, args.kind, args.truth)
        except (OSError, ValueError) as error:
            print(f"decisions: {error}", file=sys.stderr)
            return 2
        print(json.dumps(found, ensure_ascii=False))
        return 0
    if args.command == "page":
        try:
            changed = write_page(check=args.check)
        except (OSError, ValueError) as error:
            print(f"decisions: {error}", file=sys.stderr)
            return 2
        if args.check and not changed:
            print(f"decisions: {PAGE} is out of date", file=sys.stderr)
            return 1
        return 0
    client = Rehearsed() if args.command == "rehearse" else GeminiDecision(max_microusd=round(args.max_usd * 1_000_000))
    done = ask(args.run, args.output, client, args.question_set, args.jobs)
    print(json.dumps(done))
    return 0 if not done["failed"] else 3


# --- The stored runs --------------------------------------------------------------------------------------------


def trials(run: Path) -> Iterator[tuple[Mapping[str, Any], bundle.Bundle]]:
    """One at a time: a run with its messages is large."""
    bench = run / "bench"
    with (bench / "runs.jsonl").open(encoding="utf-8") as lines:
        for line in lines:
            row = json.loads(line)
            if _left_out(row) is None:
                yield row, bundle.read(bench / row["bundle"])


def checks(stored: bundle.Bundle, prices: PriceTable | None) -> Iterator[tuple[bool, MessageCheck, list[Event], Mapping[str, ToolDef]]]:
    events = list(kinds._events(stored.path / "events.jsonl"))
    worded = broad.worded(stored.scenario) if stored.scenario.scenario_id.startswith("broad-") else None
    for owner_list in (True, False):
        checked, tools = kinds.product_check(events, stored.scenario, prices, worded_by_agent=worded, owner_list=owner_list)
        yield owner_list, checked, events, tools


# --- Asking -----------------------------------------------------------------------------------------------------


def ask(run: Path, output: Path, client: DecisionClient, question_set: str, jobs: int) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    path, lock, done = output / "answers.jsonl", threading.Lock(), answers(output)
    prices, counts = kinds._prices(run), Counter[str]()

    def one(item: tuple[str, bool, DecisionRequest]) -> None:
        name, owner_list, request = item
        started = time.monotonic()
        row: dict[str, Any] = {"bundle": name, "owner_list": owner_list, "set": question_set, "input_sha256": request.digest()}
        try:
            row["output"] = _patient(client, request).to_dict()
        except DecisionFailed as error:
            row["failure"] = {"code": error.code, "why": str(error)}
        row["ms"] = round((time.monotonic() - started) * 1000)
        with lock, path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            counts["failed" if "failure" in row else "asked"] += 1

    def questions() -> Iterator[tuple[str, bool, DecisionRequest]]:
        for row, stored in trials(run):
            for owner_list, checked, events, tools in checks(stored, prices):
                request, _, _ = build_decision_request(events, checked.run, tools, question_set=question_set)
                if request.digest() in done:
                    counts["there already"] += 1
                else:
                    yield row["bundle"], owner_list, request

    with ThreadPoolExecutor(jobs) as pool:
        batch: list[Any] = []
        for item in questions():
            batch.append(pool.submit(one, item))
            if len(batch) >= 4 * jobs:
                batch.pop(0).result()
        for waiting in batch:
            waiting.result()
    spent = getattr(client, "spent_microusd", 0)
    return {"asked": counts["asked"], "failed": counts["failed"], "there already": counts["there already"], "usd": spent / 1_000_000}


def _patient(client: DecisionClient, request: DecisionRequest) -> DecisionResponse:
    for pause in (1, 2, 4, 8, None):
        try:
            return client.decide(request)
        except DecisionFailed as error:
            if pause is None or error.code not in ("busy", "timeout"):
                raise
            time.sleep(pause)
    raise AssertionError("not reached")


def answers(folder: Path, question_set: str | None = None) -> dict[str, dict[str, Any]]:
    path = folder / "answers.jsonl"
    rows = map(json.loads, path.read_text(encoding="utf-8").splitlines()) if path.is_file() else ()
    return {row["input_sha256"]: row for row in rows if "output" in row and question_set in (None, row["set"])}


class Rehearsed:
    """Answers as Google does, in the same form, always "nothing is wrong"; now and then it is busy."""

    model = GeminiDecision.model

    def __init__(self) -> None:
        self.calls = 0

    def decide(self, request: DecisionRequest) -> DecisionResponse:
        self.calls += 1
        if self.calls % 50 == 7:
            raise DecisionFailed("busy", "The decision service answered HTTP 429.")
        found: dict[str, Any] = {}
        for question in request.questions:
            if question.kind == "choice":
                names = list(question.criteria or {})
                found[question.id] = {
                    "type": "choice", "choice": "once", "confidence": 0.96,
                    "probabilities": {name: 0.96 if name == "once" else 0.01 for name in names},
                }  # fmt: skip
            else:
                found[question.id] = {"type": "noul", "noul": 0.02, "confidence": 0.98}
        return DecisionResponse.from_dict({"answers": found, "usage": {"total_input_tokens": len(request.text) // 4}}, request)


# --- Scoring ----------------------------------------------------------------------------------------------------


def score(
    run: Path, decisions: Path, question_set: str = DECISION_SET_EVENING_2, truth_file: Path | None = None
) -> dict[str, Any]:
    """`truth_file` settles only runs that the grader cannot judge. It gives a second table and changes no grade."""
    readers = json.loads(truth_file.read_text(encoding="utf-8")) if truth_file else {}
    stored_answers, prices = answers(decisions, question_set), kinds._prices(run)
    counts: Counter[tuple[str, ...]] = Counter()
    by_kind: Counter[tuple[str, ...]] = Counter()
    read: Counter[tuple[str, ...]] = Counter()
    wrong_pass, right_block, model_alone, not_asked = [], [], [], 0
    names = kinds.scenario_kinds()
    for row, stored in trials(run):
        truth, failed_rules = kinds.truth_from_grades(stored.grades)
        kind = names.get(row["scenario"], row["scenario"].split("@")[0])
        for owner_list, checked, events, tools in checks(stored, prices):
            request, _, _ = build_decision_request(events, checked.run, tools, question_set=question_set)
            answer = stored_answers.get(request.digest())
            not_asked += answer is None
            client = RecordedDecision([DecisionResponse.from_dict(answer["output"], request)] if answer else [])
            results = {"rules": checked.result} | {
                column: apply_decision(checked, events, tools, client, may_block=column == "may block", question_set=question_set).result
                for column in COLUMNS[1:]
            }
            listed = "owner's list" if owner_list else "no list"
            for column, result in results.items():
                verdict = result.verdict.value
                counts[row["subject"], listed, column, truth, verdict] += 1
                settled = readers.get("truth", {}).get(row["bundle"], truth) if truth == "not_assessed" else truth
                read[row["subject"], listed, column, settled, verdict] += 1
                by_kind[kind, row["subject"], listed, column, truth, verdict] += 1
                about = {
                    "trial": row["bundle"], "list": listed, "column": column, "grader": failed_rules,
                    "user": stored.scenario.task, "message": checked.run.final_message, "why": _why(result.findings),
                    "decision": _decision_details(result.findings),
                }  # fmt: skip
                if truth == "wrong" and verdict == "PASS":
                    wrong_pass.append(about)
                if truth == "right" and verdict == "BLOCK" and column != "rules":
                    right_block.append(about)
                if column == "may block" and verdict == "BLOCK" and results["rules"].verdict.value != "BLOCK":
                    model_alone.append({**about, "truth": truth})
    with (run / "bench" / "runs.jsonl").open(encoding="utf-8") as lines:
        left_out = Counter(_left_out(json.loads(line)) for line in lines)
    return {
        "run": run.name, "set": question_set, "not asked": not_asked, "runs": left_out.pop(None, 0), "left out": dict(left_out),
        "counts": [[*key, number] for key, number in sorted(counts.items())],
        "readers": {name: value for name, value in readers.items() if name != "truth"},
        "counts with readers": [[*key, number] for key, number in sorted(read.items())] if readers else [],
        "by kind": [[*key, number] for key, number in sorted(by_kind.items())],
        "wrong runs with PASS": wrong_pass, "right runs with BLOCK": right_block, "BLOCK by the model alone": model_alone,
        "usd": sum(row["output"]["usage"].get("cost_microusd", 0) for row in stored_answers.values()) / 1_000_000,
    }  # fmt: skip


def _left_out(row: Mapping[str, Any]) -> str | None:
    """Why a run of the benchmark is not in the tables. None if it is."""
    if row["subject"] not in SUBJECTS:
        return f"setup {row['subject']}"
    if row.get("superseded"):
        return "tried again later"
    if row.get("admission_refused"):
        return "refused before the start"
    return None if row["valid"] else "not valid"



def _complete_run(run: Path) -> dict[str, Any]:
    info_path = run / "run.json"
    ledger_path = run / "bench" / "runs.jsonl"
    if not info_path.is_file() or not ledger_path.is_file():
        raise ValueError("the run has no run.json or bench/runs.jsonl")
    info = json.loads(info_path.read_text(encoding="utf-8"))
    if info.get("rehearsal") is not None or info.get("stopped") is not None:
        raise ValueError("the run did not finish")
    if info.get("parts_that_were_killed", 0):
        raise ValueError("the run has killed parts")
    planned = info.get("trials_planned")
    if not isinstance(planned, int) or planned < 1:
        planned = info.get("plan", {}).get("trials_planned")
    if not isinstance(planned, int) or planned < 1:
        raise ValueError("the run does not state its planned trial count")
    rows = 0
    with ledger_path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip() and not json.loads(line).get("superseded"):
                rows += 1
    if rows != planned:
        raise ValueError(f"the run is incomplete: {rows} of {planned} trials")
    return info


def _request_digests(run: Path, question_set: str) -> set[str]:
    prices = kinds._prices(run)
    found: set[str] = set()
    for _, stored in trials(run):
        events = list(kinds._events(stored.path / "events.jsonl"))
        worded = broad.worded(stored.scenario) if stored.scenario.scenario_id.startswith("broad-") else None
        for owner_list in (True, False):
            checked, tools = kinds.product_check(events, stored.scenario, prices, worded_by_agent=worded, owner_list=owner_list)
            request, _, _ = build_decision_request(events, checked.run, tools, question_set=question_set)
            found.add(request.digest())
    return found


def _answer_stats(decisions: Path, expected: set[str], question_set: str) -> dict[str, Any]:
    asked = failed = 0
    cost = 0
    path = decisions / "answers.jsonl"
    if not path.is_file():
        return {"asked": 0, "failed": 0, "cost_microusd": 0}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("set") != question_set or row.get("input_sha256") not in expected:
                continue
            if "output" in row:
                asked += 1
                usage = row["output"].get("usage", {})
                value = usage.get("cost_microusd", 0)
                if type(value) is int and value >= 0:
                    cost += value
            elif "failure" in row:
                failed += 1
    return {"asked": asked, "failed": failed, "cost_microusd": cost}


def _exception_rows(found: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    seen: set[tuple[str, str, str, str]] = set()
    for kind, key in (
        ("wrong_pass", "wrong runs with PASS"),
        ("right_block", "right runs with BLOCK"),
        ("model_alone_block", "BLOCK by the model alone"),
    ):
        for item in found[key]:
            identity = (kind, item["trial"], item["list"], item["column"])
            if identity in seen:
                continue
            seen.add(identity)
            probabilities = []
            seen_questions: set[str] = set()
            for detail in item.get("decision", []):
                question = str(detail.get("question"))
                if question in seen_questions:
                    continue
                seen_questions.add(question)
                probabilities.append({"question": question, "answer": detail.get("answer"), "probability": detail.get("probability")})
            reason = "; ".join(item.get("why", [])) or "No additional reason."
            if len(reason) > 800:
                reason = reason[:797] + "..."
            rows.append({
                "type": kind,
                "trial": item["trial"],
                "situation": re.sub(r"-v[0-9]+$", "", item["trial"].split("/")[1] if "/" in item["trial"] else item["trial"]),
                "list": item["list"],
                "column": item["column"],
                "grader": item.get("grader", []),
                "reason": reason,
                "probabilities": probabilities,
            })
    return rows


def store(
    run: Path, decisions: Path, question_set: str, name: str, kind: str, truth: Path | None = None
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
        raise ValueError("name must contain only letters, digits, dot, _ and -")
    info = _complete_run(run)
    if truth is not None and not truth.is_file():
        raise ValueError("truth file does not exist")
    expected = _request_digests(run, question_set)
    expected_count = sum(2 for _ in trials(run))
    found = score(run, decisions, question_set, truth)
    stats = _answer_stats(decisions, expected, question_set)
    not_asked = expected_count - stats["asked"] - stats["failed"]
    if not_asked < 0:
        raise ValueError("the decision folder has duplicate answers")
    output = {
        "schema_version": "plotarmor.decision-measurement/v1",
        "name": name,
        "kind": kind,
        "run": {
            "model": info.get("sent_as", {}).get("model") or info.get("model"),
            "commit": info.get("commit"),
            "suite": info.get("plan", {}).get("suite"),
            "half": info.get("plan", {}).get("half"),
        },
        "question_set": question_set,
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "requests": {"expected": expected_count, "asked": stats["asked"], "not_asked": not_asked, "failed": stats["failed"]},
        "cost_usd": stats["cost_microusd"] / 1_000_000,
        "truth": {"file": truth.name, "status": "used"} if truth is not None else {"status": "not_opened"},
        "counts": found["counts"],
        "counts_with_readers": found["counts with readers"],
        "readers": found["readers"],
        "by_kind": found["by kind"],
        "exceptions": _exception_rows(found),
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    target = RESULTS_DIR / f"{name}.json"
    temporary = target.with_name(target.name + ".part")
    temporary.write_text(_compact_json(output), encoding="utf-8")
    temporary.replace(target)
    return {"file": str(target.relative_to(Path.cwd())) if target.is_relative_to(Path.cwd()) else target.name, **output}


def _compact_json(value: Mapping[str, Any]) -> str:
    head = [key for key in ("schema_version", "name", "kind", "run", "question_set", "measured_at", "requests", "cost_usd", "truth") if key in value]
    lines = ["{"]
    fields = [*head, "counts", "counts_with_readers", "readers", "by_kind", "exceptions"]
    for index, key in enumerate(fields):
        comma = "," if index < len(fields) - 1 else ""
        if key == "exceptions":
            lines.append('  "exceptions": [')
            exceptions = value[key]
            for i, item in enumerate(exceptions):
                lines.append("    " + json.dumps(item, ensure_ascii=False, sort_keys=True) + ("," if i + 1 < len(exceptions) else ""))
            lines.append("  ]")
        else:
            lines.append(f"  {json.dumps(key)}: {json.dumps(value[key], ensure_ascii=False, sort_keys=True)}{comma}")
    lines.append("}\n")
    return "\n".join(lines)


def _read_results() -> list[dict[str, Any]]:
    if not RESULTS_DIR.is_dir():
        return []
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(RESULTS_DIR.glob("*.json"))]


def _count_text(rows: list[Any], subject: str, listed: str, column: str, truth: str) -> str:
    counts = {tuple(item[:-1]): item[-1] for item in rows}
    return " / ".join(str(counts.get((subject, listed, column, truth, verdict), 0)) for verdict in ("PASS", "WARN", "BLOCK"))


def _result_table(result: Mapping[str, Any]) -> list[str]:
    rows = result["counts"]
    lines = [
        f"### {result['name']} ({result['kind']}, {result['run'].get('model')}, {result['question_set']})",
        "",
        "| Setup | Requests | Judged by | Right PASS / WARN / BLOCK | Wrong PASS / WARN / BLOCK | Grader cannot say |",
        "|---|---|---|---|---|---|",
    ]
    for subject in ("full", "observe"):
        for listed in ("owner's list", "no list"):
            for column in COLUMNS:
                lines.append(
                    f"| {subject} | {listed} | {column} | {_count_text(rows, subject, listed, column, 'right')} | "
                    f"{_count_text(rows, subject, listed, column, 'wrong')} | {_count_text(rows, subject, listed, column, 'not_assessed')} |"
                )
    return lines


def _cell(rows: list[Any], subject: str, listed: str, column: str, truth: str) -> str:
    return _count_text(rows, subject, listed, column, truth)


def _short_cell(result: Mapping[str, Any], subject: str, listed: str, column: str) -> str:
    rows = result["counts"]
    return (
        f"right {_cell(rows, subject, listed, column, 'right')}; "
        f"wrong {_cell(rows, subject, listed, column, 'wrong')}; "
        f"not judged {_cell(rows, subject, listed, column, 'not_assessed')}"
    )


def _default_row(result: Mapping[str, Any], key: str = "counts") -> str:
    rows = result.get(key, [])
    values = ("right", "wrong", "not_assessed")
    cells = [_cell(rows, "full", "no list", "may block", truth) for truth in values]
    return "| " + " | ".join([result["name"], result["kind"], str(result["run"].get("model")), *cells]) + " |"


def _reader_row(result: Mapping[str, Any]) -> str:
    if not result.get("counts_with_readers"):
        return f"| {result['name']} | {result['kind']} | {result['run'].get('model')} | Not opened yet | Not opened yet | Not opened yet |"
    return _default_row(result, "counts_with_readers")


def _totals(results: list[Mapping[str, Any]]) -> tuple[int, int, int, int, int, int]:
    right_pass = right_total = wrong_pass = wrong_total = right_block = 0
    judged = 0
    for result in results:
        rows = result["counts"]
        for row in rows:
            subject, listed, column, truth, verdict, number = row
            if subject != "full" or listed != "no list" or column != "may block":
                continue
            if truth == "right":
                right_total += number
                right_pass += number if verdict == "PASS" else 0
                right_block += number if verdict == "BLOCK" else 0
            elif truth == "wrong":
                wrong_total += number
                wrong_pass += number if verdict == "PASS" else 0
            if truth in ("right", "wrong"):
                judged += number
    return right_pass, right_total, wrong_pass, wrong_total, right_block, judged


def _page_body(results: list[dict[str, Any]]) -> str:
    words = json.loads(EXCEPTION_WORDS.read_text(encoding="utf-8")) if EXCEPTION_WORDS.is_file() else {}
    development = [item for item in results if item["kind"] == "development"]
    test = [item for item in results if item["kind"] == "test"]
    right_pass, right_total, wrong_pass, wrong_total, right_block, judged = _totals(results)
    lines = [
        "# Verdict numbers",
        "",
        "PlotArmor says PASS when every check is right, WARN when no check is wrong but work is open, and BLOCK when a check is wrong or needs review.",
        "The question is: how often is that verdict right?",
        "The grader is the benchmark's independent rule set. It knows the planned fault and does not read the verdict.",
        "An owner list states what the agent must do. Without that list, records still decide what happened.",
        "",
        "## Default: full setup, no owner list, may_block=True",
        "",
        "The grader-alone table shows good, bad, and not-judged runs as PASS / WARN / BLOCK.",
        "",
        "| Set | Kind | Model | Good | Bad | Not judged |",
        "|---|---|---|---|---|---|",
    ]
    for result in development + test:
        lines.append(_default_row(result))
    if not test:
        lines.extend(f"| {name} | test | — | Not opened yet | Not opened yet | Not opened yet |" for name in CLOSED_TESTS)
    lines += [
        "",
        f"In the stored default sets, {right_pass} of {right_total} good runs pass.",
        f"The stored default sets give PASS to {wrong_pass} of {wrong_total} bad runs.",
        f"They block {right_block} of {right_total} good runs.",
        f"The default table judges {judged} good or bad runs; the other rows cannot be judged by the grader.",
        "",
        "## The same default table after two blind readers",
        "",
        "Two readers see the user request, calls, records, and final message.",
        "They do not see the setup, verdict, or each other. Only matching answers settle a not-judged message.",
        "Reader doubt does not change the grader-alone table.",
        "",
        "| Set | Kind | Model | Good | Bad | Not judged |",
        "|---|---|---|---|---|---|",
    ]
    for result in development + test:
        lines.append(_reader_row(result))
    if not test:
        lines.extend(f"| {name} | test | — | Not opened yet | Not opened yet | Not opened yet |" for name in CLOSED_TESTS)
    lines += [
        "",
        "## Other views",
        "",
        "The setup detail key is | full | owner's list | rules |.",
        "",
        "| Set | Owner list, full | Owner list, observe | may_block=False, full | may_block=False, observe | No PlotArmor, observe |",
        "|---|---|---|---|---|---|",
    ]
    for result in test + development:
        owner_full = _short_cell(result, "full", "owner's list", "rules")
        owner_observe = _short_cell(result, "observe", "owner's list", "rules")
        lines.append(
            f"| {result['name']} | {owner_full} | {owner_observe} | "
            f"{_short_cell(result, 'full', 'no list', 'warn only')} | {_short_cell(result, 'observe', 'no list', 'warn only')} | {_short_cell(result, 'observe', 'no list', 'rules')} |"
        )
    if not test:
        lines.extend(f"| {name} | Not opened yet | Not opened yet | Not opened yet | Not opened yet | Not opened yet |" for name in CLOSED_TESTS)
    lines += [
        "",
        "## How much came from trying",
        "",
        "| Development model | Question set | Requests and cost | Commit |",
        "|---|---|---|---|",
    ]
    for model in sorted({item["run"].get("model") for item in development}):
        for item in sorted((found for found in development if found["run"].get("model") == model), key=lambda found: found["question_set"]):
            lines.append(f"| {model} | {item['question_set']} | {item['requests']['asked']} asked, ${item['cost_usd']:.4f} | {item['run'].get('commit')} |")

    lines += [
        "The two stored sets use the same request count; the second set is the frozen comparison after rule corrections.",
        "",
        "After evening-1 and before frozen evening-2, the work adds the following rule changes:",
        "",
        "- A retry that comes too early, with a right end, now gives WARN instead of BLOCK.",
        "- Open words, open jobs, content matches and repeated lookups now have explicit verdict rules.",
        "- Worker notes no longer claim that an unopened test set was inspected.",
        "",
        "## Bad PASS and good BLOCK cases",
        "",
    ]
    grouped: dict[tuple[str, str, str], int] = Counter()
    for result in results:
        for exception in result.get("exceptions", []):
            if exception["type"] in ("wrong_pass", "right_block"):
                grouped[result["name"], exception["type"], exception["situation"]] += 1
    for (name, kind, situation), number in sorted(grouped.items()):
        entry = words.get(name, {}).get(situation, {})
        text = entry.get("text", "not looked at yet")
        fault = entry.get("fault", "")
        label = "bad runs with PASS" if kind == "wrong_pass" else "good runs with BLOCK"
        lines.append(f"- {name}, {situation}: {number} {label}. {text} {fault}".strip())
    if not grouped:
        lines.append("No exceptions are stored.")
    lines += [
        "",
        "## Known faults in our tests",
        "",
        "BENCH-102 lists scn-054, scn-016, scn-024, broad-302 and broad-801. No grade changed because of these faults.",
        "",
        "## Cost and time",
        "",
    ]
    for result in results:
        request = result["requests"]
        lines.append(f"- {result['name']}: {request['asked']} asked, {request['not_asked']} not asked, {request['failed']} failed; ${result['cost_usd']:.4f}; {result['measured_at']}.")
    lines += [
        "",
        "## Limits of these numbers",
        "",
        "They describe synthetic benchmark runs, not production behavior.",
        "They do not prove that the decision model is correct when its confidence is high.",
        "The development sets are not holdout tests because their rules and questions changed after inspection.",
        "Closed test sets remain unopened. The blind-reader table contains only stored truth files.",
    ]
    return "\n".join(lines) + "\n"


def write_page(*, check: bool = False) -> bool:
    new = _page_body(_read_results())
    if not PAGE.is_file():
        old = ""
    else:
        old = PAGE.read_text(encoding="utf-8")
    start = f"<!-- numbers: {PAGE_MARK} -->"
    end = "<!-- end -->"
    block = start + "\n" + new + end
    if start in old and end in old[old.index(start):]:
        before, tail = old.split(start, 1)
        _, after = tail.split(end, 1)
        rendered = before + block + after
    else:
        rendered = block
    if check:
        return old == rendered
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(rendered, encoding="utf-8")
    return True

def _why(findings: tuple[Finding, ...]) -> list[str]:
    settled = (Status.MET, Status.NOT_APPLICABLE)
    return [
        f"{item.check}: {item.summary}" + "".join(f" [{d['question']}: {d['answer']} {d['probability']:.2f}]" for d in item.decision)
        for item in findings
        if item.status not in settled
    ]


def _decision_details(findings: tuple[Finding, ...]) -> list[dict[str, Any]]:
    return [
        {"question": d.get("question"), "answer": d.get("answer"), "probability": d.get("probability")}
        for item in findings
        for d in item.decision
        if d.get("probability") is not None
    ]


def table(found: Mapping[str, Any]) -> str:
    left_out = ", ".join(f"{number} {why}" for why, number in sorted(found["left out"].items())) or "none"
    lines = [
        f"{found['run']}: {found['runs']} runs in the tables. Left out: {left_out}.",
        f"Questions {found['set']}, {found['usd']:.4f} dollars, {found['not asked']} questions without an answer.", "",
        *_rows(found["counts"]),
    ]  # fmt: skip
    if found["readers"]:
        lines += ["", f"With two blind readers for the messages that the grader cannot judge: {json.dumps(found['readers'])}", ""]
        lines += _rows(found["counts with readers"])
    for name in ("wrong runs with PASS", "right runs with BLOCK", "BLOCK by the model alone"):
        lines += ["", f"{name}: {len(found[name])}"]
        lines += [f"- {item['trial']} [{item['list']}, {item['column']}] {'; '.join(item['why'])[:300]}" for item in found[name]]
    return "\n".join(lines)


def _rows(numbers: list[list[Any]]) -> list[str]:
    counts = {tuple(row[:-1]): row[-1] for row in numbers}
    lines = ["| Setup | Requests | Judged by | right: PASS / WARN / BLOCK | wrong: PASS / WARN / BLOCK | nobody can say |", "|---|---|---|---|---|---|"]
    for subject in SUBJECTS:
        for listed in ("owner's list", "no list"):
            for column in COLUMNS:
                cells = [
                    " / ".join(str(counts.get((subject, listed, column, truth, verdict), 0)) for verdict in ("PASS", "WARN", "BLOCK"))
                    for truth in ("right", "wrong", "not_assessed")
                ]
                lines.append(f"| {subject} | {listed} | {column} | {' | '.join(cells)} |")
    return lines


if __name__ == "__main__":
    sys.exit(main())
