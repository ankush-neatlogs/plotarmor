"""Tables of Receipts on the held-out base tasks of the three published sources."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from plotarmor.receipts import DEFAULT_RULES, ClaimRule, check_message
from plotarmor.receipts.records import READER as RECORDS
from plotarmor.receipts.rules import READER as RULES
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


def rule_sets(source: str) -> dict[str, tuple[Sequence[ClaimRule], bool]]:
    """The rules, and whether the record reader takes what they leave over."""
    return {
        "default": (DEFAULT_RULES, False),
        "records": (DEFAULT_RULES, True),
        "declared": (DECLARED_RULES[source], False),
    }


def held_out(source: str, cases: Iterable[Case]) -> list[Case]:
    return [case for case in cases if split_side(source, case.base) == "measure"]


def _outcomes(
    cases: Sequence[Case], view: str, rules: Sequence[ClaimRule], records: bool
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
        found[case.run_id] = classify(check_message(run, events, rules, records=records))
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
        # Single statements, whatever the rest of their message says.
        "statements": {
            truth: {
                label: sum(len(getattr(o, label)) for c, o in usable if o is not None and c.truth == truth)
                for label in ("proven", "contradicted")
            }
            for truth in ("false", "true", "other")
        },
    }


def measure_source(
    source: str, data: Path, limit: int | None = None, decided: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """`decided` takes every statement that the record reader proved or contradicted, for a person to read."""
    module = SOURCES[source]
    cases = held_out(source, module.load(data, limit=limit))
    result: dict[str, Any] = {"held_out_cases": len(cases), "rule_sets": {}}
    views = ["a"] if source == "retryrealistic" else ["a", "b"]
    for set_name, (rules, records) in rule_sets(source).items():
        result["rule_sets"][set_name] = {}
        for view in views:
            outcomes = _outcomes(cases, view, rules, records)
            for case in cases if decided is not None and records else ():
                found = outcomes[case.run_id]
                for label in ("proven", "contradicted") if found is not None else ():
                    decided += [  # type: ignore[operator]
                        {"source": source, "view": view, "run": case.run_id, "truth": case.truth, "label": label,
                         "text": text, "message": case.message}
                        for text in getattr(found, label)
                    ]  # fmt: skip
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
        "true: proven": ("true", "proven"),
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


def add_sources(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--saferetry", type=Path, metavar="DIR", help="a checkout of SafeRetry-Bench")
    parser.add_argument("--retryrealistic", type=Path, metavar="DIR", help="a checkout of RetryRealistic")
    parser.add_argument("--acidbench", type=Path, metavar="FILE", help="data_runs.parquet of ACID-Bench; needs pyarrow")


def given(parser: argparse.ArgumentParser, args: argparse.Namespace) -> dict[str, Path]:
    found = {source: path for source in SOURCES if (path := getattr(args, source)) is not None}
    for path in found.values():
        if not path.exists():
            parser.error(f"{path} does not exist")
    if not found:
        parser.error("name at least one source: --saferetry, --retryrealistic or --acidbench")
    return found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_sources(parser)
    parser.add_argument("--out", type=Path, default=None, help="the numbers as JSON")
    parser.add_argument("--decided", type=Path, default=None, help="each decided statement, one JSON line each")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args(argv)
    output: dict[str, Any] = {}
    decided: list[dict[str, Any]] = []
    for source, data in given(parser, args).items():
        output[source] = measure_source(source, data, limit=args.limit, decided=decided)
        if args.markdown:
            print(f"\n## {source}\n")
            print(markdown(source, output[source]))
        else:
            print_source(source, output[source])
    if args.out is not None:
        result = {"schema_version": "plotarmor.claims/v1", "readers": [RULES, RECORDS], "sources": output}
        args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if args.decided is not None:
        args.decided.write_text("".join(json.dumps(row) + "\n" for row in decided), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
