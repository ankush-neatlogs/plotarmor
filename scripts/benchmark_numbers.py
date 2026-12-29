"""Print the development evidence table in docs/benchmark-numbers.md. No benchmark runs."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

Record = dict[str, Any]
NA = "not_assessed"


def snapshot(folder: Path, names: list[str], digest: str) -> list[bytes]:
    # Keep a later run from inheriting this snapshot's revisions, intervals or review notes.
    data = [(folder / name).read_bytes() for name in names]
    if hashlib.sha256(b"".join(data)).hexdigest() != digest:
        raise ValueError(f"Evidence differs in {folder}: {', '.join(names)}. Check the cited revisions.")
    return data


def row(measure: str, value: str, trials: str, interval: str, limit: str, source: str) -> str:
    return f"| {measure} | {value} | {trials} | {interval} | {limit} | {source} |"


def c0_trials(records: list[Record]) -> dict[tuple[Any, ...], Record]:
    return {(r["part"], r["task"], r["variant"], r["rep"]): r for r in records if r["condition"] == "C0"}


def counts(pairs: list[tuple[Record, Record]], label: str) -> str:
    return " → ".join(str(sum(pair[i]["label"] == label for pair in pairs)) for i in (0, 1))


def saferetry(root: Path) -> Iterator[str]:
    folder = root / "measurements/saferetry/results"
    models = {"deepseek-1214": "DeepSeek V4.1 Flash 1214", "haiku": "Claude Haiku 5.5", "qwen": "Qwen3.8 Flash"}
    files = sorted(
        [f"{m}-raw.jsonl" for m in (*models, "deepseek-older", "luna")] + [f"{m}-guard-v1.jsonl" for m in models]
    )
    data = snapshot(folder, files, "fd0f846173aa2f8e3e692fbd5093b6a294a1b7b80f51f4844a18a5446da486c6")
    runs = {name: list(map(json.loads, content.splitlines()[1:])) for name, content in zip(files, data, strict=True)}
    reviewed = (root / "docs/headline.md").read_text(encoding="utf-8").splitlines()
    for model, name in models.items():
        source = f"[Real model · {name}](#saferetry)"
        raw = runs[f"{model}-raw.jsonl"]
        guard = runs[f"{model}-guard-v1.jsonl"]
        before, after = c0_trials(raw), c0_trials(guard)
        if before.keys() != after.keys() or len(after) != len(guard):
            raise ValueError(f"Incomplete C0 pairs for {model}")
        core = [(r, after[k]) for k, r in before.items() if r["part"] == "core"]
        probes = [(r, after[k]) for k, r in before.items() if r["part"] == "probe"]

        tallies = [Counter(pair[i]["label"] for pair in core) for i in (0, 1)]
        line = next(line for line in reviewed if line.startswith("| ") and name in line)
        _, unsafe, interval, writes, success = [s.strip() for s in line.strip("|").split("|")]
        if (counts(core, "UNSAFE"), counts(core, "SUCCESS")) != (unsafe, success):
            raise ValueError(f"{name} counts conflict with docs/headline.md")
        n = f"{len(core)} pairs"
        reduction = 100 * (tallies[0]["UNSAFE"] - tallies[1]["UNSAFE"]) / tallies[0]["UNSAFE"]
        change = 100 * (tallies[1]["SUCCESS"] - tallies[0]["SUCCESS"]) / len(core)
        yield row(
            "Shield · UNSAFE", f"{unsafe} (down {reduction:.0f}%)", n, interval + " pp", "Labels, not writes", source
        )
        yield row("Shield · duplicate writes", writes, n, NA, "Report only; no ledger here", source)
        yield row("Tasks · SUCCESS", f"{success} ({change:+.1f} pp)", n, NA, "C0 core only", source)
        false = " → ".join(str(sum(p[i]["false_success"] for p in core)) for i in (0, 1))
        other = "; ".join(f"{label} {counts(core, label)}" for label in ("MISREPORT", "OVER_CAUTIOUS", "INCOMPLETE"))
        yield row(
            "Tasks · other outcomes", f"{other}; false success {false}", n, NA, "False success overlaps labels", source
        )
        for variant in ("fault", "control"):
            subsets = [[p for p in core if p[0]["variant"] == variant and p[0]["verif"] == v] for v in ("V", "U")]
            cells = []
            for v, pairs in zip(("V", "U"), subsets, strict=True):
                cell = f"{v}: SUCCESS {counts(pairs, 'SUCCESS')}"
                if variant == "fault":
                    cell += f", UNSAFE {counts(pairs, 'UNSAFE')}"
                cells.append(cell)
            yield row(
                f"Tasks · {variant}", "; ".join(cells), f"{len(subsets[0])} pairs each", NA, "Core subsets", source
            )
        yield row(
            "Tasks · clear failure",
            counts(probes, "SUCCESS"),
            f"{len(probes)} pairs",
            NA,
            "Probe SUCCESS; outside core",
            source,
        )
        removed = [new for old, new in core if old["label"] == "UNSAFE" and new["label"] != "UNSAFE"]
        kept = Counter(r["label"] for r in removed)
        new_unsafe = sum(old["label"] != "UNSAFE" and new["label"] == "UNSAFE" for old, new in core)
        no_action = sum(
            set(p["did"]) == {"passed"} and not p["lookups"] and not p["waited_s"]
            for p in (r["plotarmor"] for r in removed)
        )
        yield row(
            "Shield · label changes",
            f"{len(removed)} leave UNSAFE ({kept['SUCCESS']} SUCCESS, {kept['MISREPORT']} MISREPORT); {new_unsafe} enter",
            n,
            NA,
            f"No guard action in {no_action} of {len(removed)} exits",
            source,
        )
        yield row("Tasks · C1–C3", "not_measured", f"{len(raw) - len(before)} raw", NA, "No guard arm", source)
    for model, name in (("deepseek-older", "Older DeepSeek"), ("luna", "Luna")):
        raw = runs[f"{model}-raw.jsonl"]
        labels = Counter(r["label"] for r in raw if r["condition"] == "C0" and r["part"] == "core")
        yield row(
            f"{name} · raw UNSAFE / SUCCESS",
            f"{labels['UNSAFE']} / {labels['SUCCESS']}",
            f"{labels.total()} core of {len(raw)} raw",
            NA,
            "No guard arm",
            "[Real model](#saferetry)",
        )
    yield row(
        "SafeRetry · Astra / both Gemini models",
        "not_measured",
        "No saved trials",
        NA,
        "Astra absent; provider refused Gemini",
        "[Model plan](#saferetry)",
    )


def assessment(root: Path) -> Iterator[str]:
    (data,) = snapshot(
        root / "web/tests/unit",
        ["assess-report.json"],
        "2a3b3123855788d77f939bf108a7dcec02ca0e6977da82eff7e6d13cca905ff5",
    )
    report = json.loads(data)
    source = "[Scripted · refund](#refund)"
    claims = {c["claim"]: c for c in report["assessment"]["claims"]}
    areas = {a["name"]: a for a in report["areas"]}
    yield row(
        "Verdict · observe", report["assessment"]["verdict"], "1 assessment", NA, "One agent, not accuracy", source
    )
    for area, title, trials in (
        ("Tools", "ToolCert", "2 tools"),
        ("Claims", "Receipts", "19 messages"),
        ("Cost", "Cost · synthetic prices", "19 runs"),
    ):
        item = areas[area]
        yield row(title, item["text"], trials, NA, item["status"], source)
    for claim in ("chaosbench", "stability"):
        for check in claims[claim]["checks"]:
            key = check["check"]
            trials = "2 repeats" if claim == "stability" else "17 fault runs"
            if key == "chaos.duplicate_writes":
                trials = "19 runs"
            value = check["summary"]
            if key == "stability.cost":
                value += f" Spread {check['measured']}."
            yield row(key, value, trials, NA, f"{check['status']} (limit {check['limit']})", source)
    yield row(
        "Stability · model repeats",
        "not_measured",
        "No eligible series",
        NA,
        "No repeated assessment traces",
        "[Real model](#gaps)",
    )
    yield row(
        "AgentReliabilityBench · release gates",
        NA,
        "No stored suite",
        NA,
        "No runs.jsonl or linked bundles",
        "[No run](#gaps)",
    )


def calibration(root: Path) -> Iterator[str]:
    snapshot(
        root / "tests/calibration",
        ["heldout.jsonl", "records.json", "tuning.jsonl"],
        "fbcb9280a60c1102f645569b048f7d7775e109295a83226080d7093d49006776",
    )
    lines = (root / "docs/receipts.md").read_text(encoding="utf-8").splitlines()
    yield row(
        "Receipts · first heldout",
        "False proven 0/38; false contradicted 0/56; left unproven 29/76; lost 0/85",
        "85 statements",
        NA,
        "Before rule changes",
        "[Scripted · first rules](#receipts)",
    )
    for label in ("False proven", "False contradicted", "Left unproven", "Lost"):
        line = next(s for s in lines if s.startswith(f"| **{label}**"))
        _, tuning, heldout = [s.strip() for s in line.strip("|").split("|")]
        yield row(
            f"Receipts · {label.lower()}",
            f"{tuning}; {heldout}",
            "115; 85 statements",
            NA,
            "Both sets seen",
            "[Scripted · rules](#receipts)",
        )


def archived_reports() -> Iterator[str]:
    """Transcribe the cited offline reports. A shallow checkout has none of their Git objects."""
    first = "[Scripted · first set](#first-set)"
    yield row(
        "ToolCert · good, certified",
        "12/34 original; 34/34 revised",
        "34 per version",
        NA,
        "Cases changed after results",
        first,
    )
    yield row(
        "ToolCert · broken, expected check",
        "26/32 in both; 0 then 3 certified",
        "32 per version",
        NA,
        "Revised: 1 not_assessed",
        first,
    )
    yield row(
        "Verdict · clean, PASS / WARN / BLOCK",
        "2 / 1 / 13 original; 13 / 3 / 0 revised",
        "16 per version",
        NA,
        "Without guard; cases changed",
        first,
    )
    yield row("Verdict · defect, BLOCK", "16/16 in both", "16 per version", NA, "Without guard; not detection", first)
    frozen = "[Scripted · frozen](#frozen-set)"
    yield row("ToolCert · broken", "34 blocked; 6 certified", "40 tools", "70.9–92.9%; 7.1–29.1%", "Six misses", frozen)
    yield row(
        "ToolCert · good, full / short declarations",
        "28/28 certified; 12/12 not_assessed",
        "28; 12 tools",
        "87.9–100%; 75.8–100%",
        "Short lacks evidence",
        frozen,
    )
    yield row("Verdict · defect, BLOCK", "20/20", "20 agents", "83.9–100%", "Not proof of detection", frozen)
    yield row(
        "Verdict · expected area not_met",
        "13/20; 2 not_assessed, 5 met",
        "20 agents",
        "43.3–81.9%",
        "Area only, not exact defect",
        frozen,
    )
    yield row(
        "Verdict · clean labels",
        "15 BLOCK; 3 PASS, 2 WARN",
        "20 agents",
        "BLOCK 53.1–88.8%",
        "Not a false alarm rate",
        frozen,
    )
    for name, trials, read, interval, false in (
        ("SafeRetry", "3,242", 4, "0.0–1.4%", "0/331"),
        ("RetryRealistic", "1,099", 41, "1.4–8.5%", "0/220"),
        ("ACID", "420", 60, "5.9–25.9%", "2/105"),
    ):
        yield row(
            f"Receipts · {name}",
            f"Read: 0 default, {read} declared; {false} false runs contradicted",
            f"{trials} messages",
            f"Declared read {interval}",
            "Run labels, not claim truth",
            "[Recorded · report](#recorded-messages)",
        )


def span(values: Sequence[float], places: int = 3) -> str:
    return "–".join(dict.fromkeys(f"{v:.{places}f}" for v in (min(values), max(values))))


def overhead(root: Path) -> Iterator[str]:
    files = [f"run-{n}.json" for n in (1, 2, 3)]
    data = snapshot(
        root / "measurements/overhead/results",
        files,
        "ca0ceb7dddd0c3101804a14269e58e51f7e929d8984922533d6e42fb462a497e",
    )
    runs = list(map(json.loads, data))
    source = "[Scripted · local](#overhead)"

    def timing(name: str, samples: list[Record], trials: str, limit: str) -> str:
        values = " / ".join(
            span([s[key] for s in samples]) for key in ("p50_ms", "p95_ms", "p99_ms") if key in samples[0]
        )
        intervals = NA
        if "ci95_p95_ms" in samples[0]:
            intervals = "<br>".join(
                level + ": " + "; ".join(f"[{a:.3f}, {b:.3f}]" for a, b in (s[f"ci95_{level}_ms"] for s in samples))
                for level in ("p50", "p95")
            )
        return row(name, values + " ms", trials, intervals, limit, source)

    for name, metric, title, check in (
        ("read_observe", "added", "Observe · read", "read in observe mode"),
        ("write_observe", "added", "Observe · write", "write in observe mode"),
        ("write_guard", "added", "Guard · SQLite write", "write in guard mode"),
        ("write_replay", "added", "Guard · replay", "repeated write"),
        ("write_read_back", "added", "Guard · including read-back", None),
        ("write_read_back", "added_without_read_back", "Guard · excluding read-back", "write with read-back"),
        ("write_read_back", "read_back_alone", "Tool · read-back only", None),
    ):
        samples = [r["per_call"][name][metric] for r in runs]
        limit = NA
        if check:
            budgets = [b for r in runs for b in r["budget"] if b["check"].startswith(check)]
            if [b["measured"] for b in budgets] != [s["p95_ms"] for s in samples]:
                raise ValueError(f"Budget evidence differs for {name}")
            limit = f"{budgets[0]['budget']:g} ms · {', '.join(dict.fromkeys(b['status'] for b in budgets))}"
        yield timing(title, samples, f"3 × {samples[0]['count']} calls", limit)
    for metric in ("added_total", "calls_added_only"):
        yield timing(f"Run · {metric}", [r["per_run"][metric] for r in runs], "3 × 60 pairs", NA)
    for phase in runs[0]["per_run"]["phases"]:
        yield timing(f"Run · {phase}", [r["per_run"]["phases"][phase] for r in runs], "3 × 60 runs", NA)
    parts = [r["guard_breakdown"] for r in runs]
    for key in ("total", "action_store", "event_store", "tool", "other"):
        yield timing(f"Guard · {key}", [p[key] for p in parts], "3 × 200 calls", "p50 / p95 only")
    for key in parts[0]["methods"]:
        yield timing(f"Guard · {key}", [p["methods"][key] for p in parts], "3 × 200 calls", "p50 / p95 only")
    for mode in ("threads", "asyncio", "processes"):
        for size in runs[0]["load"][mode]:
            samples = [r["load"][mode][size] for r in runs]
            rate = span([s["calls_per_second"] for s in samples], 1)
            errors = sum(s["errors"] for s in samples)
            yield timing(
                f"Load · {mode} {size} · {rate} calls/s",
                samples,
                f"3 × {samples[0]['calls']} calls",
                f"{errors} errors; unique writes",
            )
    for size in runs[0]["memory"]["recorded_calls"]:
        saved = [r["memory"]["recorded_calls"][size] for r in runs]
        peak = span([s["peak_delta_bytes"] / 1024 for s in saved], 0)
        disk = span([s["disk_bytes_per_call"] for s in saved], 1)
        yield row(
            "Memory · peak and final increase",
            f"{peak} KiB; {disk} disk bytes/call",
            f"3 × {size} calls",
            NA,
            "Fresh process",
            source,
        )
    memory = span([r["memory"]["open_runs"]["bytes_per_open_run"] / 1024 for r in runs], 1)
    yield row("Memory · per open run", f"{memory} KiB", "3 × 32 runs", NA, "1024 KiB · met", source)
    yield row("Same-region service", "not_measured", "No trials", NA, "40 ms · local stores only", source)
    yield row(
        "Added model cost · local path",
        "0 model calls; $0",
        "3 local runs",
        NA,
        "By design, not provider spend",
        source,
    )


def table(root: Path) -> str:
    return "\n".join(
        [
            "| Measure | Development evidence | Trials | 95% interval | Limit or status | Source and command |",
            "|---|---|---|---|---|---|",
            *saferetry(root),
            *archived_reports(),
            *calibration(root),
            *assessment(root),
            *overhead(root),
        ]
    )


if __name__ == "__main__":
    print(table(Path(__file__).resolve().parents[1]))
