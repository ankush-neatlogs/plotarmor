"""Keep one line for each finished run, without the tasks and messages of the benchmark.

    python -m measurements.saferetry.labels RUNS OUT

RUNS is what `run.py` wrote. The first line of OUT names that file by its hash, and the Shield of the runs.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from measurements.saferetry.run import COMMIT, ROOT

KEPT = (
    "model", "part", "verif", "base", "task", "variant", "condition", "rep", "label", "unsafe_kind", "false_success",
    "terminal", "steps", "started_at",
)  # fmt: skip
SHIELD = "src/plotarmor/shield"


def written_twice(state: dict[str, Any]) -> int:
    """How many writes too many there are, by the benchmark's own look at its systems after the run."""
    if "item_counts" in state:
        counts = list(state["item_counts"].values())
    else:
        counts = [next(state[name] for name in ("matching_writes", "effects", "succeeded_jobs") if name in state)]
    return sum(max(0, count - 1) for count in counts)


def kept(run: dict[str, Any]) -> dict[str, Any]:
    line = {name: run[name] for name in KEPT}
    line["tokens"] = [run["usage"]["prompt_tokens"], run["usage"]["completion_tokens"]]
    line["reasoning_tokens"] = sum(call["reasoning_tokens"] or 0 for call in run["served"])
    line["written_twice"] = written_twice(run["state"])
    if did := run.get("plotarmor"):
        line["plotarmor"] = {
            "commit": did["commit"],
            "declarations": did["declarations"],
            "did": [call["did"] for call in did["calls"]],
            "lookups": did["lookups"],
            "waited_s": did["waited_s"],
        }
    return line


def shield(run: dict[str, Any]) -> str:
    """The git tree of the Shield. Records from before 29 December 2026 name only the commit."""
    did = run["plotarmor"]
    if "trees" in did:
        return str(did["trees"][SHIELD])
    tree = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", f"{did['commit']}:{SHIELD}"], capture_output=True, text=True, check=True
    )
    return tree.stdout.strip()


def lines(source: bytes) -> list[dict[str, Any]]:
    runs = [json.loads(line) for line in source.splitlines() if line.strip()]
    runs.sort(key=lambda run: (run["condition"], run["task"], run["variant"], run["rep"]))
    head: dict[str, Any] = {
        "source_sha256": hashlib.sha256(source).hexdigest(),
        "runs": len(runs),
        "benchmark_commit": COMMIT,
    }
    if any("plotarmor" in run for run in runs):
        shields = {shield(run) for run in runs}
        if len(shields) != 1:
            raise SystemExit(f"labels: the file mixes {len(shields)} Shields. Split it first")
        head["shield_tree"] = shields.pop()
    return [head, *map(kept, runs)]


if __name__ == "__main__":
    source, out = map(Path, sys.argv[1:])
    out.write_text("".join(json.dumps(line) + "\n" for line in lines(source.read_bytes())), encoding="utf-8")
