"""Write the tables of docs/benchmark-numbers.md from the results that are stored in this repository.

    python -m scripts.benchmark_numbers            # rewrites the tables, and leaves the text around them
    python -m scripts.benchmark_numbers --check    # says whether the page is what the files give

Nothing is measured and no model is called. A number without a stored result is not in a table.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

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


def summary(root: Path) -> str:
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
}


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
    page = ROOT / PAGE
    old = page.read_text(encoding="utf-8")
    new = render(ROOT, old)
    if arguments == ["--check"]:
        print("The page is what the files give." if old == new else f"{PAGE} is out of date. Run this without --check.")
        return int(old != new)
    page.write_text(new, encoding="utf-8")
    print(f"{PAGE}: {'nothing changed' if old == new else 'written'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
