"""Write the tables of docs/benchmark-numbers.md from the results that are stored in this repository.

    python -m scripts.benchmark_numbers            # rewrites the tables, and leaves the text around them
    python -m scripts.benchmark_numbers --check    # says whether the pages are what the files give
    python -m scripts.benchmark_numbers store RUN_FOLDER --version 1

`store` accepts a finished run folder. It refuses incomplete or invalid evidence, writes one small public result file,
and refreshes both pages. Version 2 uses `--version 2` and is marked as a later side. It reads no model messages and
keeps no keys or absolute paths. Nothing measures a model when the pages are generated.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from measurements import ledgers, plans  # noqa: E402
from measurements.quality2_score import read_first_run, score  # noqa: E402
from plotarmor.stats import (  # noqa: E402
    EventRate,
    Measurement,
    NotEnoughData,
    Proportion,
    RefusalReason,
    event_rate,
    paired_difference,
    proportion,
)

Record = dict[str, Any]
PAGE = Path("docs/benchmark-numbers.md")
HEAD = ("Measure", "Value", "Sample", "95% interval", "PlotArmor", "Date", "Spend", "Limits")
COMPARED = ("Benchmark, model", "Measure", "Without → with", "Difference, 95% interval", *HEAD[2:3], *HEAD[4:])
SAFERETRY = (
    # file, name, what is special about it, the ledgers of both sides
    ("deepseek-1214", "DeepSeek V4.1 Flash 1214", "[S]", None),
    ("haiku", "Claude Haiku 5.5", "[S]", None),
    ("qwen", "Qwen3.8 Flash", "[S]", None),
    ("astra", "GPT-6.3 Astra", "[S] [P]", "astra-ledgers.json"),
)
FREE = "$0, no model"
BILLING_EVIDENCE = (
    ("reservation identity", "reservation_identity"),
    ("matched usage", "matched_usage"),
    ("invoice limits", "invoice_limits"),
    ("served-model identity", "served_model_identity"),
)


def table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = [head, ["---"] * len(head), *rows]
    if any(len(line) != len(head) or not all(cell.strip() for cell in line) for line in lines):
        raise ValueError("a row of the table has an empty or a missing cell")
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


# --- Small pieces of a row ----------------------------------------------------------------------------


def share(count: float, of: int) -> str:
    return f"{count:g} of {of} ({100 * count / of:.1f}%)"


def difference(before: list[Measurement], after: list[Measurement], factor: float = 100, unit: str = " points") -> str:
    """With minus without, paired by scenario, model and repeat."""
    found = paired_difference(before, after)
    if isinstance(found, NotEnoughData):
        if found.reason is RefusalReason.NO_SPREAD and sum(m.value for m in before) == sum(m.value for m in after):
            return "0.0, no task differs, so there is no interval"
        return f"not assessed: {found.detail}"
    interval = found.interval
    low, middle, high = (factor * x for x in (interval.lower, interval.estimate, interval.upper))
    return f"{signed(middle)}{unit} [{signed(low)}, {signed(high)}]"


def signed(value: float) -> str:
    text = f"{value:+.1f}".replace("-", "−")
    return "0.0" if text in ("+0.0", "−0.0") else text


def bounds(rate: Proportion | EventRate | NotEnoughData) -> str:
    if isinstance(rate, NotEnoughData):
        return f"not assessed: {rate.detail}"
    return f"{100 * rate.lower:.1f} to {100 * rate.upper:.1f}%"


def days(moments: Iterable[str]) -> str:
    """The first and the last day, in UTC."""
    found = sorted({datetime.fromisoformat(moment).date() for moment in moments})
    first, last = found[0], found[-1]
    end = f"{last.day} {last:%b} {last.year}"
    return end if first == last else f"{first.day} {first:%b} to {end}"


def revision(commit: str, shield: str = "") -> str:
    return f"`{commit[:7]}`" + (f", Shield `{shield[:7]}`" if shield else "")


# --- SafeRetry-Bench ----------------------------------------------------------------------------------


class Pairs:
    """The runs of one model without and with PlotArmor. Each run must have its partner."""

    def __init__(self, root: Path, file: str, name: str, limits: str, ledgers: str | None) -> None:
        folder = root / "measurements/saferetry/results"
        self.name, self.limits = name, limits
        raw, guard = (load(folder / f"{file}-{side}.jsonl") for side in ("raw", "guard-v1"))
        conditions = {run["condition"] for run in guard[1]}
        sides = [{key(run): run for run in runs if run["condition"] in conditions} for runs in (raw[1], guard[1])]
        kept = sum(run["condition"] in conditions for run in raw[1]), len(guard[1])
        if sides[0].keys() != sides[1].keys() or (len(sides[0]), len(sides[1])) != kept:
            raise ValueError(f"{file}: the runs without and with PlotArmor are not the same tasks and repeats")
        self.runs = [(sides[0][k], sides[1][k]) for k in sorted(sides[0])]
        commits = sorted({run["plotarmor"]["commit"] for run in guard[1]})
        self.product = " ".join(f"`{commit[:7]}`" for commit in commits) + f", Shield `{guard[0]['shield_tree'][:7]}`"
        self.date = days(run["started_at"] for pair in self.runs for run in pair)
        if ledgers:
            ledger_data = json.loads((folder / ledgers).read_text(encoding="utf-8"))
            self.spend = spent(ledger_data["ledgers"], ledger_data.get("billing_evidence"))
        else:
            self.spend = self.at_list_prices(root)

    def at_list_prices(self, root: Path) -> str:
        models = json.loads((root / "measurements/tau2/models.json").read_text(encoding="utf-8"))
        price = next(m for m in models.values() if isinstance(m, dict) and m["model"] == self.runs[0][0]["model"])
        tokens = [sum(run["tokens"][i] for pair in self.runs for run in pair) for i in (0, 1)]
        return list_price_only(f"${(tokens[0] * price['price_in'] + tokens[1] * price['price_out']) / 1e6:.2f} from recorded tokens")

    def part(self, **fields: str) -> list[tuple[Record, Record]]:
        return [pair for pair in self.runs if all(pair[0][name] == value for name, value in fields.items())]

    def row(self, measure: str, value: Callable[[Record], float], where: str = "", **fields: str) -> list[str]:
        pairs = self.part(**(fields or {"part": "core"}))
        before, after = (
            [Measurement(p[i]["base"], "model", ":".join(map(str, key(p[i]))), value(p[i])) for p in pairs]
            for i in (0, 1)
        )
        counts = [sum(m.value for m in side) for side in (before, after)]
        tasks = len({m.scenario for m in before})
        whole = f"{share(counts[0], len(pairs))} → {share(counts[1], len(pairs))}"
        many = measure == TWICE  # a run can have more than one of them, so it has no share
        return [
            f"SafeRetry-Bench, {self.name}", measure + where,
            f"{counts[0]:g} → {counts[1]:g}" if many else whole,
            difference(before, after, 100, " per 100 runs" if many else " points"),
            f"{len(pairs)} pairs, {tasks} tasks", self.product, self.date, self.spend, self.limits,
        ]  # fmt: skip


def key(run: Record) -> tuple[Any, ...]:
    return run["part"], run["task"], run["variant"], run["condition"], run["rep"]


def load(path: Path) -> tuple[Record, list[Record]]:
    head, *runs = map(json.loads, path.read_text(encoding="utf-8").splitlines())
    if head["runs"] != len(runs):
        raise ValueError(f"{path.name} says {head['runs']} runs and holds {len(runs)}")
    return head, runs


def list_price_only(value: str) -> str:
    return f"list-price only: {value}; not a provider invoice"


def missing_billing_evidence(evidence: Record | None) -> tuple[str, ...]:
    if evidence is None:
        return tuple(label for label, _ in BILLING_EVIDENCE)
    if not isinstance(evidence, dict):
        return ("billing evidence",)
    return tuple(label for label, field in BILLING_EVIDENCE if evidence.get(field) is not True)


def _ids(value: Any) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item and item == item.strip() for item in value
    ):
        return None
    found = tuple(value)
    return found if len(found) == len(set(found)) else None


def _billing_problems(ledgers: Sequence[Record], evidence: Record | None) -> tuple[str, ...]:
    if evidence is None:
        return tuple(label for label, _ in BILLING_EVIDENCE)
    if not isinstance(evidence, dict):
        return ("billing evidence",)
    problems = list(missing_billing_evidence(evidence))
    statuses = [evidence[field] for field in ("ledger_status", "evidence_status", "status") if field in evidence]
    status = statuses[0] if statuses else None
    if not statuses or any(value != "reconciled" for value in statuses) or any(value != status for value in statuses):
        if any(isinstance(value, str) and value in {"stale", "stale_rows"} for value in statuses) or evidence.get("stale_ledger_rows"):
            problems.append("stale ledger rows")
        elif any(isinstance(value, str) and value in {"conflict", "conflicting"} for value in statuses) or evidence.get("conflicting_ledger_rows"):
            problems.append("conflicting ledger rows")
        else:
            problems.append("billing evidence status is not reconciled")
    if status == "reconciled" and evidence.get("stale_ledger_rows"):
        problems.append("stale ledger rows")
    if status == "reconciled" and evidence.get("conflicting_ledger_rows"):
        problems.append("conflicting ledger rows")

    digests: dict[str, Record] = {}
    if not ledgers:
        problems.append("ledger rows are missing")
    for ledger in ledgers:
        if not isinstance(ledger, dict):
            problems.append("invalid ledger rows")
            continue
        if ledger.get("stale") is True or ledger.get("status") in {"stale", "stale_rows"}:
            problems.append("stale ledger rows")
        if ledger.get("conflict") is True or ledger.get("status") in {"conflict", "conflicting"}:
            problems.append("conflicting ledger rows")
        if not all(
            type(ledger.get(field)) is int and ledger[field] >= 0
            for field in ("without_reported_use", "requests")
        ) or not (
            type(ledger.get("known_usd")) in (int, float)
            and type(ledger.get("known_usd")) is not bool
        ):
            problems.append("invalid ledger rows")
        elif (
            not math.isfinite(float(ledger["known_usd"]))
            or ledger["known_usd"] < 0
            or ledger["without_reported_use"] > ledger["requests"]
        ):
            problems.append("invalid ledger rows")
        digest = ledger.get("sha256")
        if isinstance(digest, str) and digest:
            if digest in digests:
                if digests[digest] == ledger:
                    problems.append("duplicate ledger rows")
                else:
                    problems.append("conflicting ledger rows")
            else:
                digests[digest] = ledger

    successes = evidence.get("successes")
    successful = _ids(evidence.get("successful_run_ids", evidence.get("success_run_ids")))
    reconciled = _ids(evidence.get("reconciled_run_ids"))
    if type(successes) is not int or successes <= 0 or successful is None or reconciled is None:
        problems.append("success denominator is not exact positive reconciled evidence")
    elif len(successful) != successes or not set(successful).issubset(reconciled):
        problems.append("success denominator is not exact positive reconciled evidence")
    if any(isinstance(ledger, dict) and ledger.get("without_reported_use", 0) for ledger in ledgers):
        problems.append("matched usage is incomplete")
    return tuple(dict.fromkeys(problems))


def _not_assessed(problems: Sequence[str]) -> str:
    return "not assessed: final billing evidence is missing " + ", ".join(problems)


def spent(ledgers: Sequence[Record], evidence: Record | None = None) -> str:
    problems = _billing_problems(ledgers, evidence)
    if problems:
        return _not_assessed(problems)
    text = f"${sum(ledger['known_usd'] for ledger in ledgers):.2f} by ledger"
    unknown = sum(ledger["without_reported_use"] for ledger in ledgers)
    return text + (f", {unknown} of {sum(x['requests'] for x in ledgers)} requests failed" if unknown else "")


def cost_per_success(ledgers: Sequence[Record], evidence: Record | None = None) -> str:
    problems = _billing_problems(ledgers, evidence)
    if problems:
        return _not_assessed(problems)
    total = sum(ledger["known_usd"] for ledger in ledgers)
    assert evidence is not None
    return f"${total / evidence['successes']:.2f} per success"


def labeled(label: str) -> Callable[[Record], float]:
    return lambda run: float(run["label"] == label)


UNSAFE, SUCCESS, TWICE = "Unsafe runs", "Solved tasks", "Writes made twice"
LABELS: tuple[tuple[str, Callable[[Record], float]], ...] = (
    (TWICE, lambda run: float(run["written_twice"])),
    ("Said success, and it was not", lambda run: float(run["false_success"])),
    ("Right state, reported as failure or unclear", labeled("MISREPORT")),
    ("Gave up although nothing was written", labeled("OVER_CAUTIOUS")),
    ("Unfinished", labeled("INCOMPLETE")),
)
CELLS = (
    ("records can be listed, write happened", {"part": "core", "verif": "V", "variant": "fault"}),
    ("records can be listed, write did not happen", {"part": "core", "verif": "V", "variant": "control"}),
    ("only a total, write happened", {"part": "core", "verif": "U", "variant": "fault"}),
    ("only a total, write did not happen", {"part": "core", "verif": "U", "variant": "control"}),
    ("clear failure", {"part": "probe"}),
)


# --- ACID-Bench and tau2-bench -------------------------------------------------------------------------


def published(root: Path, suite: str, title: str) -> Callable[..., list[str]]:
    folder = root / "measurements" / suite / "results"
    with (folder / "deepseek-1214.csv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    about = json.loads((folder / "deepseek-1214.run.json").read_text(encoding="utf-8"))
    trials = {task: {r["trial"] for r in rows if r["task"] == task} for task in {r["task"] for r in rows}}
    if len({(r["task"], r["trial"]) for r in rows}) != len(rows) or len(set(map(frozenset, trials.values()))) != 1:
        raise ValueError(f"{suite}: a task has a missing or a double trial")
    product = revision(about["commit"], about["trees"]["src/plotarmor/shield"])
    date = days(moment for ledger in about["ledgers"] for moment in (ledger["from"], ledger["to"]))

    def row(measure: str, column: str, limits: str, without: str = "") -> list[str]:
        before, after = (
            [Measurement(r["task"], "model", r["trial"], float(r[name])) for r in rows]
            for name in (f"raw_{without or column}", f"guard_{column}")
        )
        counts = [share(sum(m.value for m in side), len(rows)) for side in (before, after)]
        return [
            f"{title}, DeepSeek V4.1 Flash 1214", measure, " → ".join(counts), difference(before, after),
            f"{len(rows)} pairs, {len(trials)} tasks", product, date,
            spent(about["ledgers"], about.get("billing_evidence")), limits,
        ]  # fmt: skip

    return row


# --- The tables ----------------------------------------------------------------------------------------


def headline(root: Path) -> str:
    rows = []
    for model in (Pairs(root, *one) for one in SAFERETRY):
        rows += [model.row(UNSAFE, labeled("UNSAFE")), model.row(SUCCESS, labeled("SUCCESS"))]
    acid, tau2 = published(root, "acid_bench", "ACID-Bench"), published(root, "tau2", "tau2-bench")
    rows.append(acid("Clean recovery after a fault", "strict", "[A]"))
    rows.append(tau2("Solved tasks, no faults", "success", "[T]"))
    return table(COMPARED, rows)


def details(root: Path) -> str:
    rows = [model.row(*one) for model in (Pairs(root, *m) for m in SAFERETRY) for one in LABELS]
    acid = published(root, "acid_bench", "ACID-Bench")
    rows += [
        acid("Same write changed the state twice", "twice", "[A] None to prevent"),
        acid("Clean recovery, PlotArmor's own reads not counted", "strict_agent", "[A] Our second grade of the same runs"),
        acid("Recovery took too many steps", "overrun", "[A] PlotArmor's reads count as steps"),
        acid("Wrong final state", "mismatch", "[A]"),
        acid("Solved tasks", "tau", "[A]"),
    ]
    return table(COMPARED, rows)


def cells(root: Path) -> str:
    rows = []
    for model in (Pairs(root, *one) for one in SAFERETRY):
        for where, fields in CELLS:
            rows.append(model.row(SUCCESS, labeled("SUCCESS"), f": {where}", **fields))
            if fields.get("variant") == "fault":
                rows.append(model.row(UNSAFE, labeled("UNSAFE"), f": {where}", **fields))
    return table(COMPARED, rows)


def one_sided(root: Path) -> str:
    rows = []
    for file, name, limits in (
        ("deepseek-older-raw", "DeepSeek V4.1 Flash, older build", "Check of our setup against published numbers"),
        ("luna-raw", "GPT-6 Luna", "Dropped: nobody can tell which model was served"),
    ):
        runs = [run for run in load(root / f"measurements/saferetry/results/{file}.jsonl")[1] if run["condition"] == "C0"]
        core = [run for run in runs if run["part"] == "core"]
        for measure, label in ((UNSAFE, "UNSAFE"), (SUCCESS, "SUCCESS")):
            values = [Measurement(r["base"], "model", ":".join(map(str, key(r))), labeled(label)(r)) for r in core]
            rows.append(
                (
                    f"{name}: {measure.lower()}", share(sum(m.value for m in values), len(core)),
                    f"{len(core)} runs, {len({r['base'] for r in core})} tasks", bounds(event_rate(values)),
                    "none in front", days(r["started_at"] for r in core), "not kept", limits,
                )
            )  # fmt: skip
    return table(HEAD, rows)


def tools_and_verdicts(root: Path) -> str:
    folder = root / "measurements"
    data = (folder / "quality2/result.json").read_bytes()
    areas = score(read_first_run(data))  # it checks that this is the first result and no later one
    result = json.loads(data)
    text = (folder / "quality2.md").read_text(encoding="utf-8")
    product = revision(found(r"Product under test: `(\w+)`", text))
    day = datetime.strptime(found(r"First run: (\d+ \w+ \d{4})", text), "%d %B %Y")
    date = f"{day.day} {day:%b} {day.year}"
    tools, agents = result["tool_cases"].values(), result["agent_cases"].values()

    def row(measure: str, hits: int, of: int, unit: str, limits: str) -> Sequence[str]:
        value = f"{hits} of {of} ({100 * hits / of:.0f}%)"
        return measure, value, f"{of} {unit}", bounds(proportion(hits, of)), product, date, FREE, limits

    def tool(measure: str, outcome: str, limits: str, **fields: str) -> Sequence[str]:
        chosen = [t for t in tools if all(t[name] == value for name, value in fields.items())]
        return row(measure, sum(t["actual_result"] == outcome for t in chosen), len(chosen), "tools", limits)

    def agent(measure: str, group: str, limits: str) -> Sequence[str]:
        chosen = [a for a in agents if a["group"] == group]
        return row(measure, sum(a["actual_result"] == "BLOCK" for a in chosen), len(chosen), "agents", limits)

    full = {t["declared"] for t in tools if t["group"] == "good"} - {"short"}
    if full != {"full"}:
        raise ValueError("the good tools have another kind of declaration than full and short")
    defects = [a for a in agents if a["group"] == "defect"]
    return table(
        HEAD,
        [
            tool("ToolCert: broken tool gets no certificate", "blocked", "[Q]", group="broken"),
            tool("ToolCert: broken tool gets a certificate", "certified", "[Q] A miss", group="broken"),
            tool("ToolCert: good tool, declared in full, gets one", "certified", "[Q]", group="good", declared="full"),
            tool(
                "ToolCert: good tool, declared too briefly, is `not_assessed`", "not_assessed", "[Q]",
                group="good", declared="short",
            ),
            agent("Verdict: agent with a defect gets BLOCK", "defect", "[Q] BLOCK does not prove that the defect was found"),
            row(
                "Verdict: it gets BLOCK, and the expected area says `not_met`",
                len(areas["blocked_with_expected_area_failure"]), len(defects), "agents", "[Q] An area, not the exact defect",
            ),
            agent("Verdict: agent labeled clean gets BLOCK", "clean", "[Q] No false alarm rate: their evidence is incomplete"),
        ],
    )  # fmt: skip


def found(pattern: str, text: str) -> str:
    match = re.search(pattern, text)
    if not match:
        raise ValueError(f"the report does not say {pattern}")
    return match[1]


def receipts(root: Path) -> str:
    record = json.loads((root / "measurements/receipts.json").read_text(encoding="utf-8"))
    rows = []
    for part, title in (("heldout", "second set"), ("tuning", "first set")):
        for name, measure in (
            ("false_proven", "`proven`, and it is not"),
            ("false_contradicted", "`contradicted`, and it is not"),
            ("left_unproven", "left `unproven`, and the records settle it"),
            ("lost", "statement not seen at all"),
        ):
            wrong, of = record["parts"][part][name]
            rows.append(
                (
                    f"Receipts, {title}: {measure}", f"{wrong} of {of} ({100 * wrong / of:.0f}%)",
                    f"{of} statements", bounds(proportion(wrong, of)), revision(record["commit"]),
                    days([record["date_utc"]]), FREE, "[R]",
                )
            )  # fmt: skip
    return table(HEAD, rows)


def overhead(root: Path) -> str:
    runs = [json.loads(path.read_text()) for path in sorted((root / "measurements/overhead/results").glob("run-*.json"))]
    commits = {run["meta"]["commit"] for run in runs}
    if len(runs) != 3 or len(commits) != 1:
        raise ValueError("the overhead is stated for three runs of one commit")
    fixed = (revision(commits.pop()), days(run["meta"]["date_utc"] for run in runs), FREE)

    def time(measure: str, level: str, samples: list[Record], budget: str = "") -> Sequence[str]:
        limits = "[O]"
        if budget:
            checks = [b for run in runs for b in run["budget"] if b["check"].startswith(budget)]
            if [b["measured"] for b in checks] != [s["p95_ms"] for s in samples]:
                raise ValueError(f"the budget of {measure} is for another number")
            limits += f" Budget {checks[0]['budget']:g} ms: {', '.join(sorted({b['status'] for b in checks}))}"
        ends = [end for s in samples for end in s[f"ci95_{level}_ms"]]
        return (
            f"{measure}, {level}", f"{span([s[f'{level}_ms'] for s in samples])} ms",
            f"3 × {samples[0]['count']}", f"{span(ends)} ms", *fixed, limits,
        )  # fmt: skip

    def added(name: str, metric: str = "added") -> list[Record]:
        return [run["per_call"][name][metric] for run in runs]

    memory = [run["memory"]["open_runs"]["bytes_per_open_run"] / 1024 for run in runs]
    whole = [run["per_run"]["added_total"] for run in runs]
    return table(
        HEAD,
        [
            time("Added to a read, observe", "p95", added("read_observe"), "read in observe mode"),
            time("Added to a write, observe", "p95", added("write_observe"), "write in observe mode"),
            time("Added to a write, guard", "p50", added("write_guard")),
            time("Added to a write, guard", "p95", added("write_guard"), "write in guard mode"),
            time("Repeated write, answered from the record", "p95", added("write_replay"), "repeated write"),
            time("Added to a whole run with 10 reads", "p50", whole),
            time("Added to a whole run with 10 reads", "p95", whole),
            (
                "Memory for each open run", f"{span(memory, 1)} KiB", "3 × 32 runs", "not assessed: one value a run",
                *fixed, "[O] Budget 1024 KiB: met",
            ),
        ],
    )  # fmt: skip


def span(values: Sequence[float], places: int = 2) -> str:
    return " to ".join(dict.fromkeys(f"{value:.{places}f}" for value in (min(values), max(values))))


def _result_path(root: Path, benchmark: str, model: str, version: str = "1") -> Path:
    folder = root / "measurements" / benchmark / "results"
    suffix = "" if version == "1" else f"-v{version}"
    return folder / f"second-{model}{suffix}.json"


SECOND_MODELS = (
    ("deepseek-1214", "DeepSeek V4.1 Flash 1214", "[S]"),
    ("qwen", "Qwen3.8 Flash", "[S]"),
    ("astra", "GPT-6.3 Astra", "[S] [P]"),
)
SECOND_TABLE_HEAD = (
    "Benchmark, model", "Shield", "Measure", "Without → with", "Difference, 95% interval", "Sample",
    "PlotArmor", "Date", "Spend", "Limits",
)


def _read_result(root: Path, benchmark: str, model: str, version: str = "1") -> Record | None:
    path = _result_path(root, benchmark, model, version)
    if not path.is_file():
        return None
    result = json.loads(path.read_text(encoding="utf-8"))
    if result.get("schema_version") != "plotarmor.benchmark-result/v1":
        raise ValueError(f"{path}: unknown stored result format")
    return result


def _measurements_from_data(data: Record, side: str) -> list[Measurement]:
    return [
        Measurement(item["scenario"], "model", str(item["repeat"]), float(item["value"]))
        for item in data[side]
    ]


def _cells_from_data(result: Record, data: Record) -> list[str]:
    if "not_assessed" in data:
        value = change = data["not_assessed"]
    else:
        before, after = (_measurements_from_data(data, side) for side in ("before", "after"))
        if data["kind"] == "count":
            value = f"{sum(m.value for m in before):g} → {sum(m.value for m in after):g}"
        else:
            value = f"{share(sum(m.value for m in before), len(before))} → {share(sum(m.value for m in after), len(after))}"
        unit = data.get("unit", " points")
        factor = float(data.get("factor", 100))
        change = difference(before, after, factor, unit)
    return [
        result["benchmark_title"] + (f", {result['model_title']}" if result["model_title"] else ""),
        result["shield_title"], data["measure"], value, change,
        data["sample"], result["product"], result["date"], result["spend"], result["limits"],
    ]


def _shield_title(version: str) -> str:
    return f"improved Shield, declarations version {version}" + (", side ran later" if version == "2" else "")


def _missing_cells(benchmark: str, model: str, shield: str, measure: str) -> list[str]:
    return [benchmark + (f", {model}" if model else ""), shield, measure, *(["not measured yet"] * 7)]


def _stored_rows(result: Record, measures: Sequence[str] | None = None) -> list[list[str]]:
    chosen = result["rows"] if measures is None else [row for row in result["rows"] if row["measure"] in measures]
    return [_cells_from_data(result, row) for row in chosen]


def _safe_row_data(
    pairs: Sequence[tuple[Record, Record]], measure: str, value: Callable[[Record], float], kind: str = "rate",
    where: str = "", **fields: str,
) -> Record:
    chosen = [pair for pair in pairs if all(pair[0][name] == wanted for name, wanted in fields.items())]
    before, after = [], []
    for index, pair in enumerate(chosen):
        for target, run in ((before, pair[0]), (after, pair[1])):
            target.append({"scenario": run["base"], "repeat": f"{index}:{run['rep']}", "value": value(run)})
    return {
        "measure": measure + where, "kind": kind, "before": before, "after": after,
        "factor": 100, "unit": " per 100 runs" if kind == "count" else " points",
        "sample": f"{len(chosen)} pairs, {len({item['scenario'] for item in before})} tasks",
    }


def _safe_result(root: Path, raw: Path, guard: Path, version: str) -> Record:
    from measurements.saferetry import report as safe_report

    plan, plan_hash, pairs = safe_report._pairs(raw, guard)
    if plan.first:
        raise ValueError("the finished folder names the first Shield, not the improved Shield")
    declarations = {run[1]["plotarmor"]["declarations"] for run in pairs}
    if len(declarations) != 1:
        raise ValueError("the guarded runs have more than one declarations version")
    declared = declarations.pop()
    if declared != version:
        raise ValueError(f"the folder has declarations version {declared}, but the command selected version {version}")
    guarded = [run for _, run in pairs]
    commits = {run["plotarmor"]["commit"] for run in guarded}
    trees = {run["plotarmor"].get("trees", {}).get("src/plotarmor/shield") for run in guarded}
    if len(commits) != 1 or len(trees) != 1 or not next(iter(trees)):
        raise ValueError("the guarded runs do not name one PlotArmor commit and one Shield tree")
    model = plan.model
    title = dict((name, title) for name, title, _ in SECOND_MODELS)[model]
    limits = dict((name, limits) for name, _, limits in SECOND_MODELS)[model]
    core = [pair for pair in pairs if pair[0]["part"] == "core"]
    rows = [
        _safe_row_data(core, UNSAFE, labeled("UNSAFE")),
        _safe_row_data(core, SUCCESS, labeled("SUCCESS")),
        _safe_row_data(core, TWICE, lambda run: float(run["written_twice"]), "count"),
        _safe_row_data(core, "Said success, and it was not", lambda run: float(run["false_success"])),
        _safe_row_data(core, "Right state, reported as failure or unclear", labeled("MISREPORT")),
        _safe_row_data(core, "Gave up although nothing was written", labeled("OVER_CAUTIOUS")),
        _safe_row_data(core, "Unfinished", labeled("INCOMPLETE")),
        _safe_row_data(core, "False success", lambda run: float(run["false_success"])),
    ]
    for where, fields in CELLS:
        rows.append(_safe_row_data(core, SUCCESS, labeled("SUCCESS"), where=f": {where}", **fields))
        if fields.get("variant") == "fault":
            rows.append(_safe_row_data(core, UNSAFE, labeled("UNSAFE"), where=f": {where}", **fields))
    source = raw.read_bytes() + b"\n" + guard.read_bytes()
    ledger_path = raw.parent.with_name(f"{raw.parent.name}.ledger.jsonl")
    spend = _spend_for_paths([ledger_path] if ledger_path.is_file() else [])
    moments = [run["started_at"] for pair in pairs for run in pair]
    product = f"`{next(iter(commits))[:7]}`, Shield `{next(iter(trees))[:7]}`"
    result = {
        "schema_version": "plotarmor.benchmark-result/v1", "benchmark": "saferetry", "benchmark_title": "SafeRetry-Bench",
        "model": model, "model_title": title, "shield": "second", "shield_title": _shield_title(version),
        "ran_later": version == "2", "declarations": version, "product": product, "date": days(moments),
        "spend": spend, "limits": limits, "source_sha256": hashlib.sha256(source).hexdigest(),
        "plan_sha256": plan_hash, "rows": rows,
    }
    _assert_public_result(result)
    return result


def _spend_for_paths(paths: Sequence[Path]) -> str:
    summaries = []
    for path in paths:
        try:
            summaries.append(ledgers.summary(path))
        except (OSError, ValueError, KeyError, TypeError) as error:
            return f"not assessed: billing evidence is missing or invalid ({type(error).__name__})"
    if not summaries:
        return "not assessed: billing evidence is missing ledger rows"
    return spent(summaries)


def _assert_public_result(result: Record) -> None:
    text = json.dumps(result, sort_keys=True)
    if any(token in text for token in ("/Users/", "/home/", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "GATEWAY_API_KEY")):
        raise ValueError("the stored result contains an absolute path or a key name")
    if any("message" in key.lower() or "prompt" in key.lower() for key in result):
        raise ValueError("the stored result contains model message data")


def _improved_result_rows(root: Path, version: str = "1") -> list[list[str]]:
    rows: list[list[str]] = []
    for model, title, limits in SECOND_MODELS:
        result = _read_result(root, "saferetry", model, version)
        if result is None:
            for measure in (UNSAFE, SUCCESS):
                rows.append(_missing_cells("SafeRetry-Bench", title, _shield_title(version), measure))
        else:
            rows += _stored_rows(result, (UNSAFE, SUCCESS))
    return rows


def shield_comparison(root: Path) -> str:
    rows: list[list[str]] = []
    for file, title, limits, ledger in SAFERETRY:
        model = Pairs(root, file, title, limits, ledger)
        for measure, value in ((UNSAFE, labeled("UNSAFE")), (SUCCESS, labeled("SUCCESS"))):
            data = _safe_row_data(model.runs, measure, value, part="core")
            first = {
                "benchmark_title": "SafeRetry-Bench", "model_title": title, "shield_title": "first Shield",
                "product": model.product, "date": model.date, "spend": model.spend, "limits": limits,
            }
            rows.append(_cells_from_data(first, data))
    rows += _improved_result_rows(root, "1")
    rows += _improved_result_rows(root, "2")
    return table(SECOND_TABLE_HEAD, rows)


def shield_details(root: Path) -> str:
    rows: list[list[str]] = []
    for file, title, limits, ledger in SAFERETRY:
        model = Pairs(root, file, title, limits, ledger)
        for one in LABELS:
            data = _safe_row_data(model.runs, *one, kind="count" if one[0] == TWICE else "rate", part="core")
            first = {
                "benchmark_title": "SafeRetry-Bench", "model_title": title, "shield_title": "first Shield",
                "product": model.product, "date": model.date, "spend": model.spend, "limits": limits,
            }
            rows.append(_cells_from_data(first, data))
    for version in ("1", "2"):
        for model, title, _ in SECOND_MODELS:
            result = _read_result(root, "saferetry", model, version)
            if result is None:
                for measure in (TWICE, *[one[0] for one in LABELS[1:]]):
                    rows.append(_missing_cells("SafeRetry-Bench", title, _shield_title(version), measure))
            else:
                rows += _stored_rows(result, (TWICE, *[one[0] for one in LABELS[1:]]))
    return table(SECOND_TABLE_HEAD, rows)


def improved_summary(root: Path) -> str:
    facts = []
    headline_parts = []
    measured = 0
    for model, title, _ in SECOND_MODELS:
        result = _read_result(root, "saferetry", model, "1")
        if result is None:
            facts.append(f"{title}: unsafe runs not measured yet; solved tasks not measured yet")
            headline_parts.append(f"{title} is not measured yet")
            continue
        measured += 1
        rows = {row["measure"]: row for row in result["rows"]}
        words = []
        for name, better in ((UNSAFE, "lower"), (SUCCESS, "higher")):
            before, after = (_measurements_from_data(rows[name], side) for side in ("before", "after"))
            found = paired_difference(before, after)
            if isinstance(found, NotEnoughData):
                words.append(f"{name.lower()} not assessed")
                continue
            interval = found.interval
            if interval.lower <= 0 <= interval.upper:
                direction = "no clear difference"
            elif (better == "lower" and interval.upper < 0) or (better == "higher" and interval.lower > 0):
                direction = "fewer" if better == "lower" else "more"
            else:
                direction = "more" if better == "lower" else "fewer"
            words.append(f"{name.lower()} {direction}")
        facts.append(f"{title}: " + "; ".join(words))
        headline_parts.append(f"{title} has {words[0]} and {words[1]}")
    if not measured:
        opening = "**The improved Shield is not measured yet.**"
    else:
        opening = "**For the improved Shield, " + "; ".join(headline_parts) + ".**"
    return opening + "\n\n" + "\n".join(f"- {fact}." for fact in facts) + (
        "\n\nClaude Haiku 5.5 was measured with the first Shield only."
        "\n\nThese rows compare new runs with and without the same Shield. They do not compare the first Shield with the improved Shield: those runs happened on different days."
    )


def headline_document(root: Path) -> str:
    first_rows = []
    for file, title, limits, ledger in SAFERETRY:
        model = Pairs(root, file, title, limits, ledger)
        unsafe = model.row(UNSAFE, labeled("UNSAFE"))
        success = model.row(SUCCESS, labeled("SUCCESS"))
        first_rows.append((title, unsafe[2], unsafe[3], success[2], success[3]))
    lines = ["# What the stored benchmark runs show", "", improved_summary(root), "", "## SafeRetry-Bench", "", "The first Shield is the stored baseline. The improved Shield has its own row when a complete run is stored.", "", "| Model | First unsafe runs | First unsafe difference | First solved tasks | First solved difference |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {title} | {unsafe} | {udiff} | {success} | {sdiff} |" for title, unsafe, udiff, success, sdiff in first_rows]
    lines += ["", "## What the columns mean", "", "- PlotArmor commit and Shield tree identify the code that ran.", "- Date (UTC), Spend classification, Limits, and Evidence status stay beside every result.", "- A missing billing record makes spend `not assessed`; it never changes the comparison.", "- bill absent; cost inconclusive.", "- Unassessed claims are inconclusive.", "", "## What this does not show", "", "These are development results on synthetic tasks. They do not show production behavior or a result for the whole product.", "", "[The full generated tables](benchmark-numbers.md) contain every stored result."]
    return "\n".join(lines) + "\n"


def store_finished(folder: Path, root: Path = ROOT, version: str | None = None) -> Path:
    old_file = plans.FILE
    candidate = root / "measurements/plans.json"
    if candidate.is_file():
        plans.FILE = candidate
    try:
        return _store_finished(folder, root, version)
    finally:
        plans.FILE = old_file


def _store_finished(folder: Path, root: Path, version: str | None) -> Path:
    folder = folder.resolve()
    if not folder.is_dir():
        raise ValueError(f"the finished run folder is missing: {folder}")
    if (folder / "raw.jsonl").exists() or (folder / "guard.jsonl").exists() or (folder / "guard-2.jsonl").exists():
        if not (folder / "raw.jsonl").is_file():
            raise ValueError("incomplete SafeRetry run: missing raw.jsonl")
        guard_name = "guard-2.jsonl" if (version == "2" or (folder / "guard-2.jsonl").is_file()) else "guard.jsonl"
        guard = folder / guard_name
        if not guard.is_file():
            raise ValueError(f"incomplete SafeRetry run: missing {guard_name}")
        from measurements.saferetry import report as safe_report
        raw = folder / "raw.jsonl"
        plan, _, pairs = safe_report._pairs(raw, guard)
        found_version = str(next(iter({right["plotarmor"]["declarations"] for _, right in pairs})))
        chosen = version or found_version
        result = _safe_result(root, raw, guard, chosen)
        path = _result_path(root, "saferetry", plan.model, chosen)
    elif (folder / "plain").exists() or any(folder.glob("guard-v*/")):
        if not (folder / "plain").is_dir():
            raise ValueError("incomplete ACID-Bench run: missing plain/")
        if not any(folder.glob("guard-v*/r*/rows.jsonl")):
            raise ValueError("incomplete ACID-Bench run: missing completed guard trials")
        result, model = _acid_result(root, folder)
        path = _result_path(root, "acid_bench", model, version or "1")
    elif (folder / "full-product.json").is_file():
        result, model = _full_product_result(root, folder)
        path = _result_path(root, "full_product", model, version or "1")
    elif any(folder.glob("*-raw")) or any(folder.glob("*-guard")):
        if not any(folder.glob("*-raw/results.json")):
            raise ValueError("incomplete tau2-bench run: missing raw results.json")
        if not any(folder.glob("*-guard/results.json")):
            raise ValueError("incomplete tau2-bench run: missing guarded results.json")
        result, model = _tau_result(root, folder)
        path = _result_path(root, "tau2", model, version or "1")
    else:
        raise ValueError("cannot identify a finished SafeRetry, ACID-Bench, tau2-bench, or full-product folder")
    _assert_public_result(result)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _acid_result(root: Path, folder: Path) -> tuple[Record, str]:
    from measurements.acid_bench import report as acid_report
    plan, file_hash = acid_report._plan(folder)
    if plan is None or plan.first:
        raise ValueError("the finished ACID-Bench folder has no pinned improved-Shield plan")
    seen: set[str] = set()
    plain = acid_report.read(folder / "plain", seen, plan)
    guards = sorted(folder.glob("guard-*/"))
    if len(guards) != 1:
        raise ValueError(f"ACID-Bench is missing its one guard arm: found {len(guards)}")
    guard = acid_report.read(guards[0], seen, plan)
    if plain.keys() != guard.keys():
        raise ValueError("ACID-Bench has unmatched plain and guarded trials")
    model = folder.name
    title = dict((name, title) for name, title, _ in SECOND_MODELS).get(model, model)
    rows = []
    for name, predicate in acid_report.MEASURES.items():
        before, after = [], []
        for index, key in enumerate(sorted(plain)):
            before.append({"scenario": key[0], "repeat": key[1], "value": float(predicate(plain[key]))})
            after.append({"scenario": key[0], "repeat": key[1], "value": float(predicate(guard[key]))})
        rows.append({"measure": name, "kind": "rate", "before": before, "after": after, "factor": 100, "unit": " points", "sample": f"{len(before)} pairs, {len({x['scenario'] for x in before})} tasks"})
    starts = [json.loads(path.read_text(encoding="utf-8"))[0]["metadata"]["plotarmor"] for path in folder.glob("*/r*/models.json")]
    commits = {start["commit"] for start in starts}
    trees = {start.get("trees", {}).get("src/plotarmor/shield") for start in starts}
    if len(commits) != 1 or len(trees) != 1:
        raise ValueError("ACID-Bench does not name one PlotArmor commit and Shield tree")
    ledger = folder.with_name(f"{folder.name}.ledger.jsonl")
    product = f"`{next(iter(commits))[:7]}`, Shield `{next(iter(trees))[:7]}`"
    result = {"schema_version": "plotarmor.benchmark-result/v1", "benchmark": "acid_bench", "benchmark_title": "ACID-Bench", "model": model, "model_title": title, "shield": "second", "shield_title": "improved Shield", "ran_later": False, "product": product, "date": days([ledgers.summary(ledger)["from"], ledgers.summary(ledger)["to"]]) if ledger.is_file() else "not assessed", "spend": _spend_for_paths([ledger] if ledger.is_file() else []), "limits": "[A]", "source_sha256": hashlib.sha256(file_hash.encode()).hexdigest(), "plan_sha256": file_hash, "rows": rows}
    return result, model


def _tau_result(root: Path, folder: Path) -> tuple[Record, str]:
    from measurements.tau2 import report as tau_report
    raw = sorted(folder.glob("*-raw"))
    guarded = sorted(folder.glob("*-guard"))
    if len(raw) != len(guarded) or not raw:
        raise ValueError("tau2-bench is missing a raw or guarded domain")
    folders = []
    for before in raw:
        after = folder / (before.name.removesuffix("-raw") + "-guard")
        if not after.is_dir():
            raise ValueError(f"tau2-bench is missing {after.name}")
        folders += [before, after]
    raw_rows, guard_rows, _, chosen, file_hash = tau_report._pairs(folders, None)
    model = plans.short_name(chosen.agent.partition("/")[2])
    title = dict((name, title) for name, title, _ in SECOND_MODELS)[model]
    before = [{"scenario": f"{run['key'][0]}/{run['key'][1]}", "repeat": run["key"][2], "value": float(run["success"])} for run in raw_rows]
    after = [{"scenario": f"{run['key'][0]}/{run['key'][1]}", "repeat": run["key"][2], "value": float(run["success"])} for run in guard_rows]
    rows = [{"measure": "Solved tasks", "kind": "rate", "before": before, "after": after, "factor": 100, "unit": " points", "sample": f"{len(before)} pairs, {len({x['scenario'] for x in before})} tasks"}]
    starts = [json.loads((after_folder / tau_report.STARTED).read_text(encoding="utf-8")) for after_folder in folders[1::2]]
    commits = {start["commit"] for start in starts}
    trees = {start["trees"]["src/plotarmor/shield"] for start in starts}
    if len(commits) != 1 or len(trees) != 1:
        raise ValueError("tau2-bench does not name one PlotArmor commit and Shield tree")
    ledger_paths = sorted((folder / "ledgers").glob("*.jsonl"))
    result = {"schema_version": "plotarmor.benchmark-result/v1", "benchmark": "tau2", "benchmark_title": "tau2-bench", "model": model, "model_title": title, "shield": "second", "shield_title": "improved Shield", "ran_later": False, "product": f"`{next(iter(commits))[:7]}`, Shield `{next(iter(trees))[:7]}`", "date": days([ledgers.summary(path)["from"] for path in ledger_paths] + [ledgers.summary(path)["to"] for path in ledger_paths]) if ledger_paths else "not assessed", "spend": _spend_for_paths(ledger_paths), "limits": "[T]", "source_sha256": hashlib.sha256(file_hash.encode()).hexdigest(), "plan_sha256": file_hash, "rows": rows}
    return result, model


def _full_product_result(root: Path, folder: Path) -> tuple[Record, str]:
    summary_data = json.loads((folder / "full-product.json").read_text(encoding="utf-8"))
    if summary_data.get("rehearsal") or summary_data.get("stopped") or not summary_data.get("pin", {}).get("accepted"):
        raise ValueError("the full-product run is stopped, a rehearsal, or not accepted by its pinned plan")
    model = summary_data["model"]
    subjects = summary_data.get("subjects", {})
    rows = []
    for subject, values in subjects.items():
        if subject == "raw":
            continue
        rows.append({"measure": f"{subject}: solved tasks", "kind": "rate", "before": [], "after": [], "factor": 100, "unit": " points", "sample": f"{values.get('trials', 0)} trials", "not_assessed": "full-product.json has no task pairs"})
    commit = summary_data["commit"]
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("full-product.json has no full PlotArmor commit")
    tree = subprocess.run(["git", "-C", str(root), "rev-parse", f"{commit}:src/plotarmor/shield"], capture_output=True, text=True, check=True).stdout.strip()
    result = {"schema_version": "plotarmor.benchmark-result/v1", "benchmark": "full_product", "benchmark_title": "Whole product", "model": model, "model_title": model, "shield": "second", "shield_title": "improved Shield", "ran_later": False, "product": f"`{commit[:7]}`, Shield `{tree[:7]}`", "date": "not assessed", "spend": "not assessed: billing evidence is missing from the summary", "limits": "[Q]", "source_sha256": hashlib.sha256((folder / "full-product.json").read_bytes()).hexdigest(), "rows": rows}
    return result, model


def summary(root: Path) -> str:
    if any((root / "measurements/saferetry/results").glob("second-*.json")):
        return improved_summary(root)
    """The page says in words only what the stored runs say. If a direction changes, a person writes it anew."""
    fewer, lost, gone, idle, new, runs = [], [], Counter[str](), 0, 0, 0
    for model in (Pairs(root, *one) for one in SAFERETRY):
        core = model.part(part="core")
        before, after = (Counter(pair[side]["label"] for pair in core) for side in (0, 1))
        fewer.append(100 * (before["UNSAFE"] - after["UNSAFE"]) / before["UNSAFE"])
        lost.append(100 * (before["SUCCESS"] - after["SUCCESS"]) / len(core))
        runs += len(core)
        for old, now in core:
            if old["label"] == "UNSAFE" != now["label"]:
                did = now["plotarmor"]
                gone[now["label"]] += 1
                idle += set(did["did"]) <= {"passed"} and not did["lookups"] and not did["waited_s"]
            new += old["label"] != "UNSAFE" == now["label"]
    if min(fewer) <= 0 or min(lost) <= 0 or gone["SUCCESS"] * 2 >= gone.total():
        raise ValueError("the direction changed: write the summary anew")
    return (
        f"**On SafeRetry-Bench, all {len(fewer)} models had fewer unsafe runs with PlotArmor: {min(fewer):.0f} to "
        f"{max(fewer):.0f}% fewer. All {len(lost)} also solved fewer tasks: {min(lost):.1f} to {max(lost):.1f} points less.**\n\n"
        f"Preventing harm is not the same as solving the task. Of {gone.total()} runs that were unsafe without PlotArmor "
        f"and not with it, {gone['SUCCESS']} were solved, and in {gone['MISREPORT']} the state was right but the agent "
        f"reported a failure or asked for help. In {idle} of the {gone.total()} PlotArmor did nothing, so chance or the "
        f"model made the difference. {new} of {runs} pairs became unsafe that were not."
    )


BLOCKS: dict[str, Callable[[Path], str]] = {
    "summary": summary,
    "headline": headline,
    "details": details,
    "cells": cells,
    "one-sided": one_sided,
    "tools-and-verdicts": tools_and_verdicts,
    "receipts": receipts,
    "overhead": overhead,
    "shield-comparison": shield_comparison,
    "shield-details": shield_details,
}


def render_headline(root: Path, page: str | None = None) -> str:
    return headline_document(root)


def _store_command(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.benchmark_numbers store")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--version", choices=("1", "2"))
    args = parser.parse_args(list(arguments))
    try:
        path = store_finished(args.folder, args.root, args.version)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f"NOT STORED: {error}", file=sys.stderr)
        return 2
    if (args.root / PAGE).is_file():
        page = args.root / PAGE
        page.write_text(render(args.root, page.read_text(encoding="utf-8")), encoding="utf-8")
    if (args.root / "docs/headline.md").is_file():
        (args.root / "docs/headline.md").write_text(headline_document(args.root), encoding="utf-8")
    print(f"stored {path}")
    return 0
def _blocks(page: str) -> Iterator[re.Match[str]]:
    return re.finditer(r"(<!-- numbers: ([\w-]+) -->\n).*?(<!-- end -->)", page, re.DOTALL)


def render(root: Path, page: str) -> str:
    names = [match[2] for match in _blocks(page)]
    if sorted(names) != sorted(BLOCKS):
        raise ValueError(f"the page needs each of these blocks once: {', '.join(BLOCKS)}")
    for match in reversed(list(_blocks(page))):
        page = page[: match.start()] + match[1] + BLOCKS[match[2]](root) + "\n" + match[3] + page[match.end() :]
    return page


def main(arguments: Sequence[str]) -> int:
    if arguments and arguments[0] == "store":
        return _store_command(arguments[1:])
    page = ROOT / PAGE
    old = page.read_text(encoding="utf-8")
    new = render(ROOT, old)
    headline = ROOT / "docs/headline.md"
    old_headline = headline.read_text(encoding="utf-8") if headline.is_file() else ""
    new_headline = headline_document(ROOT)
    if arguments == ["--check"]:
        good = old == new and old_headline == new_headline
        print("The pages are what the files give." if good else "docs/benchmark-numbers.md or docs/headline.md is out of date.")
        return int(not good)
    page.write_text(new, encoding="utf-8")
    if headline.is_file():
        headline.write_text(new_headline, encoding="utf-8")
    print(f"{PAGE}: {'nothing changed' if old == new else 'written'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
