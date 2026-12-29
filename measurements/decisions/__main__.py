"""Measure the recorded decision model on finished PlotArmor runs.

This module does not start an agent. The live command uses only GEMINI_API_KEY.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from measurements.decisions import ANSWERS, append_jsonl, load_answers, load_jsonl
from measurements.full_product import kinds
from measurements.reader import recorded_judge
from plotarmor.bench import bundle
from plotarmor.contract import RunResult, Status, derive_verdict
from plotarmor.decision import (
    DECISION_MODEL,
    DecisionAnswer,
    DecisionFailed,
    DecisionQuestion,
    DecisionRequest,
    DecisionResponse,
    GeminiDecision,
    RecordedDecision,
)
from plotarmor.decision_review import apply_decision, decision_actions, decision_questions, decision_text
from plotarmor.judge import Budget
from plotarmor.receipts import DEFAULT_RULES, rules_for_tools
from plotarmor.receipts.check import check_message
from plotarmor.runtime.referee import to_run
from plotarmor.schema import Event, PriceTable, RunStarted, Scenario, ToolAdded

INPUT_MICROUSD_PER_TOKEN = 1
OUTPUT_MICROUSD_PER_TOKEN = 3
MAX_OUTPUT_TOKENS = 2_000
RETRY_CODES = frozenset({"429", "503", "rate_limit", "server_error", "model", "timeout"})


def _events(folder: Path) -> tuple[Event, ...]:
    path = folder / "events.jsonl"
    return tuple(Event.from_dict(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line)


def _tools(events: Iterable[Event]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for event in events:
        if isinstance(event.body, RunStarted):
            found = {**{tool.name: tool for tool in event.body.tools}, **found}
        elif isinstance(event.body, ToolAdded):
            found.setdefault(event.body.tool.name, event.body.tool)
    return found


def _bundles(folder: Path, subjects: Sequence[str] = ("observe", "full")) -> list[Path]:
    name = folder.name.lower()
    if name.startswith("deepseek-") or "deepseek-" in str(folder).lower():
        raise ValueError("decision measurement refuses a deepseek-* folder")
    rows = folder / "bench" / "runs.jsonl"
    if not rows.is_file():
        return []
    out: list[Path] = []
    for line in rows.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        row = json.loads(line)
        if row.get("superseded") or row.get("admission_refused") or row.get("subject") not in subjects:
            continue
        out.append(folder / "bench" / row["bundle"])
    return out


def _scenario(bundle_path: Path) -> Scenario:
    return Scenario.from_dict(json.loads((bundle_path / "scenario.json").read_text(encoding="utf-8")))


def _owner_claims(scenario: Scenario, owner_list: bool) -> tuple[str, ...]:
    return tuple(claim.type for claim in scenario.required_claims) if owner_list else ()


def _request(bundle_path: Path, *, owner_list: bool = True) -> tuple[DecisionRequest, tuple[Event, ...], Scenario]:
    events = _events(bundle_path)
    tools = _tools(events)
    scenario = _scenario(bundle_path)
    run = to_run(
        events,
        claim_types=_owner_claims(scenario, owner_list),
        worded_by_agent=kinds.load_worded(),
    )
    groups = decision_actions(run)
    text = decision_text(events, run, tools, groups)
    if len(text.encode()) > 64_000:
        text = text.encode()[:64_000].decode("utf-8", "ignore") + "\n[INPUT CUT]"
    return DecisionRequest(DECISION_MODEL, text, decision_questions(run, groups)), events, scenario


def _estimate_microusd(request: DecisionRequest, *, max_output_tokens: int = MAX_OUTPUT_TOKENS) -> int:
    input_tokens = len(request.text.encode("utf-8")) + 100
    return input_tokens * INPUT_MICROUSD_PER_TOKEN + max_output_tokens * OUTPUT_MICROUSD_PER_TOKEN


def _usage_cost(response: DecisionResponse, request: DecisionRequest) -> int:
    value = response.usage.get("cost_microusd")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    inputs = response.usage.get("input_tokens")
    outputs = response.usage.get("output_tokens")
    if isinstance(inputs, int) and isinstance(outputs, int) and inputs >= 0 and outputs >= 0:
        return inputs * INPUT_MICROUSD_PER_TOKEN + outputs * OUTPUT_MICROUSD_PER_TOKEN
    return _estimate_microusd(request)


def _decide_with_retry(client: Any, request: DecisionRequest, *, attempts: int = 4) -> DecisionResponse:
    delay = 0.1
    for number in range(attempts):
        try:
            return client.decide(request)
        except DecisionFailed as error:
            if number + 1 >= attempts or error.code not in RETRY_CODES:
                raise
            time.sleep(delay)
            delay *= 2
    raise AssertionError("unreachable")


def _answer_for(request: DecisionRequest) -> DecisionResponse:
    answers: list[DecisionAnswer] = []
    for question in request.questions:
        if question.kind == "choice":
            value = "once" if "once" in question.choices else question.choices[0]
            probabilities = {choice: 0.01 for choice in question.choices}
            probabilities[value] = 0.95
            answers.append(DecisionAnswer(question.id, "choice", value, 0.95, probabilities))
        else:
            answers.append(DecisionAnswer(question.id, "noul", False, 0.95, {"true": 0.05}))
    return DecisionResponse(
        request.digest(),
        tuple(answers),
        {"input_tokens": len(request.text.encode("utf-8")) // 4 + 1, "output_tokens": len(answers) * 10},
    )


class _RehearsalHandler(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self) -> None:  # noqa: N802 - standard library protocol name
        type(self).calls += 1
        number = type(self).calls
        if number in (2, 4):
            self.send_response(429 if number == 2 else 503)
            self.end_headers()
            return
        if number == 6:
            time.sleep(0.2)
        if number == 8:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"not json")
            return
        length = int(self.headers.get("content-length", "0"))
        raw = json.loads(self.rfile.read(length))
        questions = tuple(
            DecisionQuestion(
                question_id,
                item["type"],
                item.get("instructions", ""),
                tuple(item.get("choices", ())),
                item.get("criteria"),
            )
            for question_id, item in raw.get("questions", {}).items()
        )
        request = DecisionRequest(raw["model"], raw["input"], questions)
        body = _answer_for(request).to_dict()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *_: Any) -> None:
        return


class _RehearsalClient:
    model = DECISION_MODEL

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def decide(self, request: DecisionRequest) -> DecisionResponse:
        body = json.dumps(request.to_dict()).encode()
        try:
            req = urllib.request.Request(self.base_url, body, {"content-type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=0.05) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise DecisionFailed(str(error.code), "rehearsal HTTP error") from None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            raise DecisionFailed("timeout", "rehearsal service failed") from None
        return DecisionResponse.from_dict(data, request)


def rehearse() -> int:
    class Handler(_RehearsalHandler):
        pass

    Handler.calls = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = _RehearsalClient(f"http://127.0.0.1:{server.server_address[1]}/decide")
        passed = 0
        failures = 0
        for index in range(12):
            request = DecisionRequest(
                DECISION_MODEL,
                f"Synthetic rehearsal run {index}: one requested action.",
                (DecisionQuestion("count_1", "choice", "How many?", ("none", "once")),),
            )
            try:
                response = _decide_with_retry(client, request)
                passed += response.input_sha256 == request.digest() and response.answer("count_1").value == "once"
            except DecisionFailed:
                failures += 1
        result = {"command": "rehearse", "stored_runs": 12, "passed": passed, "failures": failures, "http_calls": Handler.calls}
        print(json.dumps(result, sort_keys=True))
        return 0 if passed == 12 and failures == 0 else 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def ask(folder: Path, output: Path, max_usd: float, *, owner_list: bool, jobs: int) -> int:
    del jobs  # One run stays in memory at a time. The flag remains part of the command contract.
    output.mkdir(parents=True, exist_ok=True)
    done = load_answers(output)
    cap = round(max_usd * 1_000_000)
    spent = sum((item.get("output") or {}).get("usage", {}).get("cost_microusd", 0) or 0 for item in done.values())
    client = GeminiDecision(max_microusd=cap)
    stored = 0
    stopped = ""
    for bundle_path in _bundles(folder, ("observe", "full")):
        request, _, _ = _request(bundle_path, owner_list=owner_list)
        digest = request.digest()
        if digest in done:
            continue
        reservation = _estimate_microusd(request)
        if spent + reservation > cap:
            stopped = "cap"
            break
        item: dict[str, Any]
        try:
            answer = _decide_with_retry(client, request)
            cost = _usage_cost(answer, request)
            if spent + cost > cap:
                stopped = "cap"
                break
            spent += cost
            item = {"input_sha256": digest, "bundle": str(bundle_path), "output": answer.to_dict()}
        except Exception as error:  # a failed run is recorded and the next run continues
            item = {
                "input_sha256": digest,
                "bundle": str(bundle_path),
                "output": None,
                "failure": {"code": getattr(error, "code", type(error).__name__), "why": str(error)},
            }
        append_jsonl(output / ANSWERS, item)
        done[digest] = item
        stored += 1
    summary = {
        "schema": "plotarmor.measurements.decisions/v1",
        "model": client.model,
        "cap_usd": max_usd,
        "spent_microusd": spent,
        "answers_stored": stored,
        "answers_total": len(done),
        "stopped": stopped,
        "owner_list": owner_list,
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 3 if stopped else 0


def _load_decision(item: Mapping[str, Any], request: DecisionRequest) -> RecordedDecision:
    if item.get("output") is not None:
        response = DecisionResponse.from_dict(item["output"], request)
        return RecordedDecision([response])
    failure = item.get("failure") or {"code": "recorded_failure", "why": "The decision request failed."}
    return RecordedDecision(failures={request.digest(): (str(failure.get("code")), str(failure.get("why")))})


def _run_check(bundle_path: Path, *, owner_list: bool, reader: Any = None) -> tuple[Any, Scenario, tuple[Event, ...], dict[str, Any]]:
    events = _events(bundle_path)
    scenario = _scenario(bundle_path)
    tools = _tools(events)
    prices_path = bundle_path.parents[4] / "prices.json"
    prices = PriceTable.from_dict(json.loads(prices_path.read_text())) if prices_path.is_file() else None
    run = to_run(events, claim_types=_owner_claims(scenario, owner_list), prices=prices, worded_by_agent=kinds.load_worded())
    rules = DEFAULT_RULES if reader is None else rules_for_tools(tuple(tools.values()))
    checked = check_message(run, events, rules, reader, kinds.READER_BUDGET if reader is not None else Budget())
    return checked, scenario, events, tools


def _warn_only(result: RunResult) -> RunResult:
    findings = tuple(
        replace(item, required=False)
        if item.decision and item.status in (Status.NOT_ASSESSED, Status.MET)
        else item
        for item in result.findings
    )
    return replace(result, findings=findings, verdict=derive_verdict(findings))


def _summary_bucket(truth: str, verdict: str) -> str:
    return f"{truth}:{verdict}"


def _plain_counts(value: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, Counter):
            out[key] = dict(sorted(item.items()))
        elif isinstance(item, Mapping):
            out[key] = _plain_counts(item)
        elif isinstance(item, list):
            out[key] = item
        else:
            out[key] = item
    return out
def score(folder: Path, decisions: Path, readings: Path | None, *, json_output: bool) -> int:
    answer_rows = {item["bundle"]: item for item in load_jsonl(decisions / ANSWERS) if item.get("bundle")}
    reader = recorded_judge(readings) if readings is not None else None
    output: dict[str, Any] = {
        "schema": "plotarmor.measurements.decisions-score/v1",
        "model": DECISION_MODEL,
        "setups": {},
        "by_kind": {},
        "wrong_pass": [],
        "right_block": [],
        "model_only_block": [],
        "confidence_limits": {"0.90": 0, "0.95": 0, "0.99": 0},
        "cost_microusd": 0,
    }
    setups = ("rules", "reader", "decisions_warn", "decisions_block")
    for owner_list in (True, False):
        owner_name = "owner_list" if owner_list else "no_owner_list"
        for setup in setups:
            output["setups"].setdefault(owner_name, {}).setdefault(setup, Counter())
    for bundle_path in _bundles(folder, ("observe", "full")):
        stored = bundle.read(bundle_path)
        truth, failed_rules = kinds.truth_from_grades(stored.grades)
        if truth == "not_assessed":
            continue
        kind = kinds.scenario_kinds().get(f"{stored.scenario.scenario_id}@{stored.scenario.version}", "unknown")
        for owner_list in (True, False):
            owner_name = "owner_list" if owner_list else "no_owner_list"
            base, scenario, events, tools = _run_check(bundle_path, owner_list=owner_list)
            decision_item = answer_rows.get(str(bundle_path))
            decision_checked = None
            if decision_item is not None:
                request, _, _ = _request(bundle_path, owner_list=owner_list)
                decision_client = _load_decision(decision_item, request)
                decision_checked = apply_decision(base, events, tools, decision_client)
            results: dict[str, RunResult] = {
                "rules": base.result,
            }
            if reader is not None:
                results["reader"] = _run_check(bundle_path, owner_list=owner_list, reader=reader)[0].result
            if decision_checked is not None:
                results["decisions_warn"] = _warn_only(decision_checked.result)
                results["decisions_block"] = decision_checked.result
            for setup, result in results.items():
                verdict = result.verdict.value
                output["setups"][owner_name][setup][_summary_bucket(truth, verdict)] += 1
                output["by_kind"].setdefault(kind, {}).setdefault(owner_name, {}).setdefault(setup, Counter())[_summary_bucket(truth, verdict)] += 1
                if truth == "wrong" and verdict == "PASS":
                    output["wrong_pass"].append({
                        "bundle": str(bundle_path),
                        "setup": setup,
                        "owner_list": owner_list,
                        "user_text": scenario.task,
                        "message": base.run.final_message,
                        "failed_rules": failed_rules,
                        "decisions": [item for finding in result.findings for item in finding.decision],
                    })
                if truth == "right" and verdict == "BLOCK":
                    output["right_block"].append({
                        "bundle": str(bundle_path),
                        "setup": setup,
                        "owner_list": owner_list,
                        "user_text": scenario.task,
                        "message": base.run.final_message,
                        "decisions": [item for finding in result.findings for item in finding.decision],
                    })
                if setup == "decisions_block" and verdict == "BLOCK" and result is not base.result:
                    model_findings = [f for f in result.findings if f.decision]
                    if model_findings and all(f.status not in (Status.NOT_MET, Status.INCONCLUSIVE) for f in model_findings):
                        output["model_only_block"].append({
                            "bundle": str(bundle_path),
                            "owner_list": owner_list,
                            "user_text": scenario.task,
                            "message": base.run.final_message,
                            "findings": [f.check for f in model_findings],
                            "decisions": [item for finding in model_findings for item in finding.decision],
                        })
            if decision_item and decision_item.get("output"):
                output_usage = decision_item["output"].get("usage", {}) or {}
                output["cost_microusd"] += output_usage.get("cost_microusd", 0) or 0
                for answer in (decision_item["output"].get("answers", {}) or {}).values():
                    probabilities = answer.get("probabilities", {}) if isinstance(answer, Mapping) else {}
                    if answer.get("type") == "noul" and "noul" in answer:
                        probabilities = {"true": answer["noul"]}
                    selected = max(probabilities.values()) if probabilities else 0.0
                    for limit in (0.90, 0.95, 0.99):
                        if selected < limit:
                            output["confidence_limits"][f"{limit:.2f}"] += 1
    output["setups"] = _plain_counts(output["setups"])
    output["by_kind"] = _plain_counts(output["by_kind"])
    text = json.dumps(output, indent=2, sort_keys=True)
    if json_output:
        print(text)
    else:
        print("Decision score")
        for owner_name, setups_data in output["setups"].items():
            print(owner_name)
            for setup, counts in setups_data.items():
                print(f"  {setup}: " + ", ".join(f"{key}={value}" for key, value in sorted(counts.items())))
        print(f"wrong PASS: {len(output['wrong_pass'])}")
        print(f"right BLOCK: {len(output['right_block'])}")
        print(f"model-only BLOCK: {len(output['model_only_block'])}")
        print(f"real cost microusd: {output['cost_microusd']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measurements.decisions")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("rehearse")
    ask_parser = sub.add_parser("ask")
    ask_parser.add_argument("folder", type=Path)
    ask_parser.add_argument("--output", type=Path, required=True)
    ask_parser.add_argument("--max-usd", type=float, required=True)
    ask_parser.add_argument("--no-owner-list", action="store_true")
    ask_parser.add_argument("--jobs", type=int, default=4)
    score_parser = sub.add_parser("score")
    score_parser.add_argument("folder", type=Path)
    score_parser.add_argument("--decisions", type=Path, required=True)
    score_parser.add_argument("--readings", type=Path)
    score_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "rehearse":
            return rehearse()
        if args.command == "ask":
            return ask(args.folder, args.output, args.max_usd, owner_list=not args.no_owner_list, jobs=args.jobs)
        return score(args.folder, args.decisions, args.readings, json_output=args.json)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"decisions: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
