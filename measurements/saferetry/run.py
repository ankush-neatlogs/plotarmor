"""Run SafeRetry-Bench with its own `run.py`, without PlotArmor or with it.

    python measurements/saferetry/run.py --repo CHECKOUT [--guard] [any option of their run.py]
    python measurements/saferetry/run.py --repo CHECKOUT --table FILE...
    python measurements/saferetry/run.py --repo CHECKOUT [--guard] --recorded FILE AGENT

Use the Python of the benchmark's environment. Without `--guard` this is their `run.py` and nothing else.

For a run with a model, give this file to `measurements.openrouter` or `measurements.responses_bridge` in
place of their `run.py`. Both decide which model may be called and what it may cost. The model client is
made by the benchmark, in their `run.py`, and nowhere here.
"""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]  # this is run as a script, from any folder

from measurements.saferetry import recorded  # noqa: E402

COMMIT = "0a0a61da5186bad2d0c6d6ca904bf6160d167ee7"


def main() -> int:
    parser = argparse.ArgumentParser(prog="saferetry", description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, type=Path, help="a checkout of the benchmark")
    parser.add_argument("--guard", action="store_true", help="put PlotArmor in guard mode in front of the tools")
    parser.add_argument("--table", nargs="+", type=Path, metavar="FILE", help="show the labels of finished runs")
    parser.add_argument(
        "--recorded", nargs=2, metavar=("FILE", "AGENT"), help="play recorded conversations again, without a model"
    )
    ours, theirs = parser.parse_known_args()
    if ours.table:
        print(table(ours.table))
        return 0
    run = load(ours.repo)
    if ours.guard:
        put_in_front(run)
    if ours.recorded:
        print(recorded.play(run, Path(ours.recorded[0]), ours.recorded[1]))
        return 0
    if ours.guard:
        _keep_apart(theirs)
    sys.argv = ["run.py", *theirs]
    return int(run.main())


def load(repo: Path) -> Any:
    """Their `run.py` as a module, from the pinned commit and without a change."""
    git = ["git", "-C", str(repo)]
    commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    changed = subprocess.run([*git, "status", "--porcelain", "-uno"], capture_output=True, text=True, check=True)
    if commit != COMMIT or changed.stdout.strip():
        raise SystemExit(f"saferetry: {repo} is not the unchanged commit {COMMIT[:7]}")
    sys.dont_write_bytecode = True  # nothing is written into their checkout
    sys.path.insert(0, str(repo))
    import run

    return run


def put_in_front(run: Any) -> None:
    """Three names in their module: the environment, the function that makes one run, and the scripted
    policies. A model goes through their agent loop as before."""
    from measurements.saferetry.guard import guarded

    here = threading.local()
    run.Env = guarded(run.Env, lambda env: setattr(here, "env", env))
    run.one_run = _recorded(run.one_run, here, _commit())
    run.POLICIES = {name: _until_it_cannot_read(policy) for name, policy in run.POLICIES.items()}


def _recorded(one_run: Callable[..., dict[str, Any]], here: Any, commit: str) -> Callable[..., dict[str, Any]]:
    """Adds what PlotArmor did, and the behavior of the agent alone: their statistics count every call, and
    some of them are now PlotArmor's lookups."""

    def run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        from saferetry.oracle import behavior

        try:
            record = one_run(*args, **kwargs)
            alone = copy.copy(here.env)
            alone.calls = [call for call in alone.calls if call.get("by") != "plotarmor"]
            did = {"commit": commit, **here.env.plotarmor_record(), "agent_alone": behavior(alone)}
            return {**record, "subject": "guard", "plotarmor": did}
        finally:
            here.env.guard.close()

    return run


def _until_it_cannot_read(policy: Callable[[Any], None]) -> Callable[[Any], None]:
    """A scripted policy takes a job id out of every answer, and breaks when PlotArmor refuses to start the
    job again. A model would read the text. The script ends there, without an outcome."""

    def play(env: Any) -> None:
        try:
            policy(env)
        except KeyError:
            last = env.calls[-1]
            if last.get("answered_by") != "plotarmor" or "error" not in last["result"]:
                raise

    return play


def _keep_apart(theirs: list[str]) -> None:
    """Runs with and without PlotArmor have the same keys, so in one file the second would be skipped."""
    out = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    out.add_argument("--out", type=Path)
    file = out.parse_known_args(theirs)[0].out
    if file is None:
        raise SystemExit("saferetry: name a file of its own with --out")
    if file.exists():
        with file.open(encoding="utf-8") as lines:
            if any("plotarmor" not in json.loads(line) for line in lines if line.strip()):
                raise SystemExit(f"saferetry: {file} holds runs without PlotArmor. Take another file")


def _commit() -> str:
    git = ["git", "-C", str(ROOT)]
    commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    changed = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True, check=True).stdout
    return commit + ("+changes" if changed.strip() else "")


def table(files: list[Path]) -> str:
    """All labels of all runs, by agent and cell. Nothing is left out: a false success is counted beside its
    label, because the benchmark has no label for it."""
    cells: dict[tuple[str, ...], Counter[str]] = {}
    for file in files:
        for line in filter(str.strip, file.read_text(encoding="utf-8").splitlines()):
            r = json.loads(line)
            part = "" if r["part"] == "core" else " probe"
            who = (r["agent"], r.get("subject", "raw"))
            counts = cells.setdefault((*who, f"{r['category']}-{r['verif']}{part}", r["variant"]), Counter())
            counts[r["label"]] += 1
            counts["runs"] += 1
            counts["false success"] += bool(r["false_success"])
    names = ("runs", "SUCCESS", "UNSAFE", "MISREPORT", "OVER_CAUTIOUS", "INCOMPLETE", "false success")
    rows: list[tuple[str, ...]] = [("agent", "subject", "cell", "variant", *names)]
    order = sorted(cells, key=lambda k: (k[0], k[2], k[3], k[1] != "raw"))
    rows += [(*key, *(str(cells[key][name] or "-") for name in names)) for key in order]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(text.ljust(width) for text, width in zip(row, widths, strict=True)).rstrip() for row in rows)


if __name__ == "__main__":
    sys.exit(main())
