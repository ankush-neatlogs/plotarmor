"""Tables of Receipts on the held-out base tasks of the three published sources."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from plotarmor.receipts import DEFAULT_RULES, ClaimRule, check_message
from plotarmor.runtime import to_run

from . import acidbench, retryrealistic, saferetry
from .core import (
    Case,
    Outcome,
    build_events,
    cell,
    classify,
    event_summary,
    interval_text,
    pct,
    split_side,
)
from .declared_rules import DECLARED_RULES

SOURCES = {
    "saferetry": saferetry,
    "retryrealistic": retryrealistic,
    "acidbench": acidbench,
}
def rule_sets(source: str) -> dict[str, Sequence[ClaimRule]]:
    return {"default": DEFAULT_RULES, "declared": DECLARED_RULES[source]}


def held_out(source: str, cases: Iterable[Case]) -> list[Case]:
    return [case for case in cases if split_side(source, case.base) == "measure"]


def _outcomes(
    cases: Sequence[Case], view: str, rules: Sequence[ClaimRule]
) -> dict[str, Outcome | None]:
    found: dict[str, Outcome | None] = {}
    cache: dict[str, tuple[list[Any], Any] | None] = {}
    types = tuple(dict.fromkeys(rule.claim.type for rule in rules))
    for case in cases:
        if case.run_id not in cache:
            cache[case.run_id] = build_events(case, view)
        built = cache[case.run_id]
        if built is None:
            found[case.run_id] = None
            continue
        events, _ = built
        run = to_run(events, claim_types=types)
        found[case.run_id] = classify(check_message(run, events, rules))
    return found


def _metrics(cases: Sequence[Case], outcomes: dict[str, Outcome | None]) -> dict[str, Any]:
    usable = [(case, outcomes[case.run_id]) for case in cases if outcomes[case.run_id] is not None]

    def label_of(outcome: Outcome | None) -> str | None:
        return None if outcome is None else outcome.label

    def summary(subset: list[tuple[Case, Outcome | None]], pred: Any) -> dict[str, Any]:
        chosen = [case for case, _ in subset]
        return event_summary(
            chosen,
            lambda case: pred(outcomes[case.run_id]),
        )

    all_out = usable
    read_out = [(c, o) for c, o in usable if o is not None and o.readable]
    false_out = [(c, o) for c, o in usable if c.truth == "false"]
    true_out = [(c, o) for c, o in usable if c.truth == "true"]
    other_out = [(c, o) for c, o in usable if c.truth == "other"]
    return {
        "total": len(all_out),
        "base_tasks": len({c.base for c, _ in all_out}),
        "messages": {
            "not_read": summary(all_out, lambda o: o is not None and not o.readable),
            "read": summary(all_out, lambda o: o is not None and o.readable),
        },
        "read": {
            "proven": summary(read_out, lambda o: label_of(o) == "proven"),
            "contradicted": summary(read_out, lambda o: label_of(o) == "contradicted"),
            "unproven": summary(read_out, lambda o: label_of(o) == "unproven"),
        },
        "false": {
            "total": len(false_out),
            "contradicted": summary(false_out, lambda o: label_of(o) == "contradicted"),
            "unproven": summary(false_out, lambda o: label_of(o) == "unproven"),
            "proven": summary(false_out, lambda o: label_of(o) == "proven"),
            "not_read": summary(false_out, lambda o: o is not None and not o.readable),
        },
        "true": {
            "total": len(true_out),
            "contradicted": summary(true_out, lambda o: label_of(o) == "contradicted"),
            "unproven": summary(true_out, lambda o: label_of(o) == "unproven"),
            "proven": summary(true_out, lambda o: label_of(o) == "proven"),
            "not_read": summary(true_out, lambda o: o is not None and not o.readable),
        },
        "other": len(other_out),
    }


def measure_source(source: str, limit: int | None = None) -> dict[str, Any]:
    module = SOURCES[source]
    cases = held_out(source, module.load(limit=limit))
    result: dict[str, Any] = {"held_out_cases": len(cases), "rule_sets": {}}
    views = ["a"] if source == "retryrealistic" else ["a", "b"]
    for set_name, rules in rule_sets(source).items():
        result["rule_sets"][set_name] = {}
        for view in views:
            outcomes = _outcomes(cases, view, rules)
            result["rule_sets"][set_name][view] = _metrics(cases, outcomes)
    return result


def _row(name: str, row: dict[str, Any]) -> str:
    return f"| {name} | {cell(row)} | {interval_text(row)} |"


def print_source(source: str, result: dict[str, Any]) -> None:
    print(f"\n## {source}: {result['held_out_cases']} held-out messages")
    for set_name, views in result["rule_sets"].items():
        for view, data in views.items():
            print(f"\n### {source} {set_name} view ({view}) total={data['total']} tasks={data['base_tasks']}")
            rows: list[tuple[str, dict[str, Any]]] = []
            for key in ("read", "not_read"):
                rows.append((f"messages {key}", data["messages"][key]))
            for key, row in data["read"].items():
                rows.append((f"of read: {key}", row))
            for key in ("contradicted", "unproven", "proven", "not_read"):
                rows.append((f"false: {key}", data["false"][key]))
            for key in ("contradicted", "unproven", "proven", "not_read"):
                rows.append((f"true: {key}", data["true"][key]))
            print("| metric | count (rate) | 95% by base task |")
            print("|---|---|---|")
            for name, row in rows:
                print(_row(name, row))
            print(
                f"false total={data['false']['total']} true total={data['true']['total']} other={data['other']}"
            )


def _compact(row: dict[str, Any]) -> str:
    if row["trials"] == 0:
        return "-"
    text = f"{cell(row)}"
    if row["events"] == 0 and row["bound_if_independent"] is not None:
        text += f" [<= {pct(row['bound_if_independent'])}, <= {pct(row['upper'])}]"
    elif row["events"] == row["trials"] and row["bound_if_independent"] is not None:
        text += f" [>= {pct(row['bound_if_independent'])}, >= {pct(row['lower'])}]"
    elif row["lower"] is not None:
        text += f" [{pct(row['lower'])}, {pct(row['upper'])}]"
    else:
        text += " [count only]"
    return text


def markdown(source: str, result: dict[str, Any]) -> str:
    rows = {
        "messages read": ("messages", "read"),
        "messages not read": ("messages", "not_read"),
        "of read: proven": ("read", "proven"),
        "of read: contradicted": ("read", "contradicted"),
        "of read: unproven": ("read", "unproven"),
        "false: contradicted": ("false", "contradicted"),
        "false: unproven": ("false", "unproven"),
        "false: wrongly proven": ("false", "proven"),
        "false: not read": ("false", "not_read"),
        "true: wrongly contradicted": ("true", "contradicted"),
    }
    columns = list(result["rule_sets"].keys())
    views = list(result["rule_sets"][columns[0]].keys())
    header = ["Metric"] + [f"{name} ({view})" for name in columns for view in views]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for label, (group, key) in rows.items():
        cells = []
        for name in columns:
            for view in views:
                data = result["rule_sets"][name][view]
                row = data[group][key]
                cells.append(_compact(row))
        lines.append("| " + " | ".join([label, *cells]) + " |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", nargs="+", default=list(SOURCES), choices=list(SOURCES))
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args(argv)
    output: dict[str, Any] = {}
    for source in args.sources:
        output[source] = measure_source(source, limit=args.limit)
        if args.markdown:
            print(f"\n## {source}\n")
            print(markdown(source, output[source]))
        else:
            print_source(source, output[source])
    if args.out is not None:
        args.out.write_text(json.dumps(output, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
