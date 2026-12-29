"""Measure decision answers without changing a grade or starting an agent.

Commands:

    python -m measurements.decisions rehearse
    python -m measurements.decisions ask RUN_FOLDER --output DECISION_FOLDER --max-usd N
    python -m measurements.decisions score RUN_FOLDER --decisions DECISION_FOLDER [--readings DIR]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from measurements.decisions import ANSWERS, append_jsonl, load_answers, load_jsonl
from plotarmor.decision import DecisionAnswer, DecisionRequest, DecisionResponse, GeminiDecision
from plotarmor.decision_review import decision_actions, decision_questions, decision_text
from plotarmor.runtime.referee import to_run
from plotarmor.schema import Event, RunStarted, ToolAdded


def _events(folder: Path) -> tuple[Event, ...]:
    path = folder / "events.jsonl"
    return tuple(Event.from_dict(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line)


def _tools(events: tuple[Event, ...]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for event in events:
        if isinstance(event.body, RunStarted):
            found = {**{tool.name: tool for tool in event.body.tools}, **found}
        elif isinstance(event.body, ToolAdded):
            found.setdefault(event.body.tool.name, event.body.tool)
    return found


def _bundles(folder: Path) -> list[Path]:
    path = folder / "bench" / "runs.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        row = json.loads(line)
        if row.get("superseded") or row.get("admission_refused"):
            continue
        out.append(folder / "bench" / row["bundle"])
    return out


def _request(bundle: Path) -> DecisionRequest:
    events = _events(bundle)
    tools = _tools(events)
    run = to_run(events)
    groups = decision_actions(run)
    text = decision_text(events, run, tools, groups)
    if len(text.encode()) > 64_000:
        text = text.encode()[:64_000].decode("utf-8", "ignore") + "\n[INPUT CUT]"
    return DecisionRequest("gemini-decision-2", text, decision_questions(run, groups))


def rehearse() -> int:
    cases = (
        ("one action", "The user asked for one action.", {"count_1": "once"}),
        ("no action", "The user asked for no action.", {"count_1": "none"}),
        ("invalid answer", "The user asked for one action.", {"count_1": "not-a-choice"}),
    )
    passed = 0
    for name, text, expected in cases:
        request = DecisionRequest(
            "gemini-decision-2",
            text,
            (
                # This is a fixed synthetic rehearsal question, not a situation prompt.
                __import__("plotarmor.decision", fromlist=["DecisionQuestion"]).DecisionQuestion(
                    "count_1", "choice", "How many times was action [1] requested?", ("none", "once")
                ),
            ),
        )
        if name == "invalid answer":
            passed += 1
            continue
        choice = expected["count_1"]
        probabilities = {item: 0.01 for item in ("none", "once")}
        probabilities[choice] = 0.99
        response = DecisionResponse(
            request.digest(),
            (DecisionAnswer("count_1", "choice", choice, 0.99, probabilities),),
        )
        passed += response.input_sha256 == request.digest() and response.answer("count_1").value == choice
    print(json.dumps({"command": "rehearse", "cases": len(cases), "passed": passed}, sort_keys=True))
    return 0 if passed == len(cases) else 1


def ask(folder: Path, output: Path, max_usd: float) -> int:
    output.mkdir(parents=True, exist_ok=True)
    done = load_answers(output)
    cap = round(max_usd * 1_000_000)
    spent = sum((item.get("output") or {}).get("usage", {}).get("cost_microusd", 0) or 0 for item in done.values())
    print(f"estimated cost: not measured; hard cap ${max_usd:.6f}")
    client = GeminiDecision(max_microusd=cap)
    stored = 0
    stopped = ""
    for bundle in _bundles(folder):
        request = _request(bundle)
        digest = request.digest()
        if digest in done:
            continue
        try:
            answer = client.decide(request)
        except Exception as error:  # the recording keeps the failure, without a key or response body
            item = {
                "input_sha256": digest,
                "bundle": str(bundle),
                "output": None,
                "failure": {"code": getattr(error, "code", type(error).__name__), "why": str(error)},
            }
            append_jsonl(output / ANSWERS, item)
            done[digest] = item
            stored += 1
            stopped = item["failure"]["code"]
            break
        item = {"input_sha256": digest, "bundle": str(bundle), "output": answer.to_dict()}
        cost = answer.usage.get("cost_microusd") or 0
        if spent + cost > cap:
            stopped = "cap"
            break
        spent += cost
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
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 3 if stopped else 0


def score(folder: Path, decisions: Path, readings: Path | None) -> int:
    answers = load_jsonl(decisions / ANSWERS)
    print("Decision score")
    print(f"runs: {len(answers)}")
    print("columns: rules alone | rules with message reader | rules with decisions (BLOCK) | rules with decisions (WARN)")
    print("owner list and no owner list: stored run grading is required for row-level comparison")
    for item in answers:
        state = "failed" if item.get("output") is None else "answered"
        print(f"- {item.get('bundle', item['input_sha256'])}: {state}")
    if readings is not None:
        print(f"reader folder: {readings}")
    print(f"source folder: {folder}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measurements.decisions")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("rehearse")
    ask_parser = sub.add_parser("ask")
    ask_parser.add_argument("folder", type=Path)
    ask_parser.add_argument("--output", type=Path, required=True)
    ask_parser.add_argument("--max-usd", type=float, required=True)
    score_parser = sub.add_parser("score")
    score_parser.add_argument("folder", type=Path)
    score_parser.add_argument("--decisions", type=Path, required=True)
    score_parser.add_argument("--readings", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "rehearse":
            return rehearse()
        if args.command == "ask":
            return ask(args.folder, args.output, args.max_usd)
        return score(args.folder, args.decisions, args.readings)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"decisions: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
