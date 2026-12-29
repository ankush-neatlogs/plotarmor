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
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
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
    args = parser.parse_args(argv)
    if args.command == "score":
        found = score(args.run, args.decisions, args.question_set, args.truth)
        print(json.dumps(found, indent=1, ensure_ascii=False) if args.json else table(found))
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
    wrong_pass, wrong_warn, right_block, model_alone, not_asked = [], [], [], [], 0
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
                }  # fmt: skip
                if truth == "wrong" and verdict == "PASS":
                    wrong_pass.append(about)
                if truth == "wrong" and verdict == "WARN":
                    wrong_warn.append(about)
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
        "wrong runs with PASS": wrong_pass, "wrong runs with WARN": wrong_warn, "right runs with BLOCK": right_block, "BLOCK by the model alone": model_alone,
        "usd": _spent(decisions, question_set),
    }  # fmt: skip


def _spent(folder: Path, question_set: str) -> float:
    """All that was asked, also when two equal runs gave the same question."""
    with (folder / "answers.jsonl").open(encoding="utf-8") as lines:
        rows = [row for row in map(json.loads, lines) if row["set"] == question_set and "output" in row]
    return sum(row["output"]["usage"].get("cost_microusd", 0) for row in rows) / 1_000_000


def _left_out(row: Mapping[str, Any]) -> str | None:
    """Why a run of the benchmark is not in the tables. None if it is."""
    if row["subject"] not in SUBJECTS:
        return f"setup {row['subject']}"
    if row.get("superseded"):
        return "tried again later"
    if row.get("admission_refused"):
        return "refused before the start"
    return None if row["valid"] else "not valid"


def _why(findings: tuple[Finding, ...]) -> list[str]:
    settled = (Status.MET, Status.NOT_APPLICABLE)
    return [
        f"{item.check}: {item.summary}" + "".join(f" [{d['question']}: {d['answer']} {d['probability']:.2f}]" for d in item.decision)
        for item in findings
        if item.status not in settled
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
