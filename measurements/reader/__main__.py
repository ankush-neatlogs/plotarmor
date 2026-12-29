"""Read full-product final messages once and record the judge answers.

This command reads finished bundles. It does not start an agent or rerun a trial.

    python -m measurements.reader RUN_FOLDER --out READER_FOLDER
    python -m measurements.reader RUN_FOLDER --out READER_FOLDER --continue --cap-usd 2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from measurements import reader
from plotarmor.bench import bundle
from plotarmor.judge import Budget, OpenRouterJudge
from plotarmor.receipts import check_message, read_message, rules_for_tools
from plotarmor.receipts.rules import asked
from plotarmor.runtime.referee import to_run
from plotarmor.schema import Event, JudgeInput, ModelUsage, RunStarted, ToolAdded, sha256_of

MAX_OUTPUT_TOKENS = 2_000
TIMEOUT_MS = 40_000
DEFAULT_CAP_USD = 2.0


def _events(path: Path) -> tuple[Event, ...]:
    return tuple(Event.from_dict(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line)


def _tools(events: Iterable[Event]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for event in events:
        if isinstance(event.body, RunStarted):
            found = {**{tool.name: tool for tool in event.body.tools}, **found}
        elif isinstance(event.body, ToolAdded):
            found.setdefault(event.body.tool.name, event.body.tool)
    return found


def _full_bundles(run: Path) -> Iterable[Path]:
    path = run / "bench" / "runs.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        record = json.loads(line)
        if record.get("superseded") or record.get("subject") != "full":
            continue
        yield run / "bench" / record["bundle"]


def _cost_ceiling(message: str, model: str) -> int:
    prompt_tokens = len(message.encode("utf-8")) + 100
    usage = ModelUsage("estimate", model, prompt_tokens, MAX_OUTPUT_TOKENS)
    from plotarmor.judge.model import READER_PRICES

    cost = READER_PRICES.cost_of(usage)
    if cost is None:
        raise ValueError(f"the reader has no price for {model}")
    return cost


def _load_answers(path: Path) -> tuple[dict[str, dict[str, Any]], int, int, int, int]:
    found: dict[str, dict[str, Any]] = {}
    spent = input_tokens = output_tokens = failures = 0
    if not path.is_file():
        return found, spent, input_tokens, output_tokens, failures
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        item = json.loads(line)
        digest = item["input_sha256"]
        found[digest] = item
        usage = (item.get("output") or {}).get("usage") or {}
        spent += usage.get("cost_microusd") or 0
        input_tokens += usage.get("input_tokens") or 0
        output_tokens += usage.get("output_tokens") or 0
        failures += int(item.get("output") is None)
    return found, spent, input_tokens, output_tokens, failures


def _append(path: Path, item: Mapping[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(item, sort_keys=True, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def record(run: Path, out: Path, *, cap_usd: float, continue_run: bool) -> dict[str, Any]:
    if out.exists() and not continue_run and any(out.iterdir()):
        raise ValueError(f"{out} is not empty; use --continue to add to it")
    out.mkdir(parents=True, exist_ok=True)
    answers_path = out / reader.ANSWERS
    done, spent, input_tokens, output_tokens, failures = _load_answers(answers_path)
    cap_microusd = round(cap_usd * 1_000_000)
    judge = OpenRouterJudge()
    scanned = 0
    stored = 0
    stopped = ""
    for directory in _full_bundles(run):
        scanned += 1
        try:
            bundle.read(directory)
        except bundle.BundleError as error:
            raise ValueError(str(error)) from error
        events = _events(directory / "events.jsonl")
        if not events:  # nothing ran, because ToolCert did not admit a tool
            continue
        tools = _tools(events)
        rules = rules_for_tools(tuple(tools.values()))
        built = to_run(events, claim_types=tuple(rule.claim.type for rule in rules))
        message = built.final_message  # as it was recorded: it can differ from what the benchmark wrote down
        if message is None or not message.strip():
            continue
        reading = read_message(message, rules)
        if not reading.unclassified or not any(not rule.high_risk for rule in rules):  # nothing that a reader may read
            continue
        request = JudgeInput(
            message,
            tuple(asked(rule) for rule in rules if not rule.high_risk),
            MAX_OUTPUT_TOKENS,
            cap_microusd,
            TIMEOUT_MS,
        )
        digest = request.digest()
        if digest in done:
            continue
        ceiling = _cost_ceiling(request.message, judge.model)
        if spent + ceiling > cap_microusd:
            stopped = f"cap before {digest}"
            break
        checked = check_message(built, events, rules, judge, Budget(
            MAX_OUTPUT_TOKENS,
            cap_microusd,
            TIMEOUT_MS,
        ))
        sent = checked.judge.request
        if sent is None or sent.digest() != digest:
            raise ValueError("the reader request changed while it was checked")
        output = checked.judge.output
        item: dict[str, Any] = {"input_sha256": digest, "output": None}
        if output is not None:
            item["output"] = output.to_dict()
            spent += output.usage.cost_microusd or 0
            input_tokens += output.usage.input_tokens or 0
            output_tokens += output.usage.output_tokens or 0
        else:
            item["failure"] = {
                "code": checked.judge.why.partition("(")[2].partition(")")[0] or "model",
                "why": checked.judge.why,
            }
            failures += 1
        _append(answers_path, item)
        done[digest] = item
        stored += 1
        if output is None and "budget" in checked.judge.why.lower():
            stopped = f"budget after {digest}"
            break
    summary = {
        "schema_version": "plotarmor.reader-recording/v1",
        "run": str(run),
        "model": judge.model,
        "cap_usd": cap_usd,
        "spent_microusd": spent,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "bundles_scanned": scanned,
        "answers_stored": stored,
        "answers_total": len(done),
        "failures": failures,
        "stopped": stopped,
        "answers_sha256": sha256_of([json.loads(line) for line in answers_path.read_text(encoding="utf-8").splitlines() if line]),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cap-usd", type=float, default=DEFAULT_CAP_USD)
    parser.add_argument("--continue", dest="continue_run", action="store_true")
    args = parser.parse_args(argv)
    try:
        summary = record(args.run, args.out, cap_usd=args.cap_usd, continue_run=args.continue_run)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"reader: {error}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 3 if summary["stopped"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
