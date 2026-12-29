"""Run SafeRetry-Bench with its own `run.py`, without PlotArmor or with it.

    python measurements/saferetry/run.py --repo CHECKOUT [--guard] [any option of their run.py]
    OPENROUTER_API_KEY=... python measurements/saferetry/run.py --repo CHECKOUT [--guard] \\
        --model deepseek-1214 --cap-usd 20 --out FOLDER/guard.jsonl [any other option of their run.py]
    python measurements/saferetry/run.py --repo CHECKOUT --table FILE...
    python measurements/saferetry/run.py --repo CHECKOUT [--guard] --recorded FILE AGENT

Use the Python of the benchmark's environment. Without `--guard` this is their `run.py` and nothing else.

A model of OpenRouter is named with `--model` and reached only through gate.py. For GPT-6.3 Astra, give this
file to `measurements.responses_bridge` in place of their `run.py`. Both decide which model may be called and
what it may cost. The model client is made by the benchmark, in their `run.py`, and nowhere here.
"""

from __future__ import annotations

import argparse
import atexit
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]  # this is run as a script, from any folder

from measurements.responses_bridge import exact_price  # noqa: E402
from measurements.saferetry import gate, recorded  # noqa: E402

COMMIT = "0a0a61da5186bad2d0c6d6ca904bf6160d167ee7"
# What decides in a run with PlotArmor. A commit alone does not say whether two runs had the same Shield.
PRODUCT = ("src/plotarmor/shield", "src/plotarmor/runtime", "src/plotarmor")


def main() -> int:
    parser = argparse.ArgumentParser(prog="saferetry", description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, type=Path, help="a checkout of the benchmark")
    parser.add_argument("--guard", action="store_true", help="put PlotArmor in guard mode in front of the tools")
    parser.add_argument("--table", nargs="+", type=Path, metavar="FILE", help="show the labels of finished runs")
    parser.add_argument(
        "--recorded", nargs=2, metavar=("FILE", "AGENT"), help="play recorded conversations again, without a model"
    )
    parser.add_argument("--model", metavar="NAME", help="a model of measurements/tau2/models.json, through OpenRouter")
    parser.add_argument("--cap-usd", type=exact_price, help="nothing is sent that could pass this, at list prices")
    parser.add_argument(
        "--ledger", type=Path, help="what was spent; both sides may share it. Without this: beside the folder of --out"
    )
    ours, theirs = parser.parse_known_args()
    if (ours.model is None) != (ours.cap_usd is None) or (ours.ledger and not ours.model):
        parser.error("--model needs --cap-usd, and --cap-usd and --ledger need --model")
    if ours.table:
        print(table(ours.table))
        return 0
    file = None if ours.recorded else out_file(theirs, ours.repo)
    run = load(ours.repo)
    which = product() if ours.guard else {}
    if ours.guard:
        put_in_front(run, which)
    if ours.recorded:
        print(recorded.play(run, Path(ours.recorded[0]), ours.recorded[1]))
        return 0
    if file and (ours.guard or ours.model):
        _keep_apart(file, which)
    if file and ours.model:
        return gate.run(ours.model, ours.cap_usd, ours.ledger, file, theirs, lambda: int(run.main()))
    sys.argv = ["run.py", *theirs]
    return int(run.main())


def load(repo: Path) -> Any:
    """Their `run.py` as a module, from the pinned commit and without a change."""
    unchanged(repo)
    read_no_caches()
    sys.path.insert(0, str(repo))
    import run

    return run


def read_no_caches() -> None:
    """For this process and those that it starts, until they end: Python takes no compiled file from beside a
    source, because git cannot say if the two fit. It looks in an empty folder, and writes nothing there."""
    empty = tempfile.mkdtemp(prefix="no-compiled-files-")
    atexit.register(shutil.rmtree, empty, ignore_errors=True)
    sys.pycache_prefix = os.environ["PYTHONPYCACHEPREFIX"] = empty
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


def unchanged(repo: Path) -> None:
    """Stop unless the checkout is the pinned commit and holds nothing else. An extra module could be imported
    by the benchmark, also one that git ignores. Only the caches of Python and pytest may be there."""

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout

    if git("rev-parse", "HEAD").strip() != COMMIT:
        raise SystemExit(f"saferetry: {repo} is not the unchanged commit {COMMIT[:7]}")
    found = git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignored").split("\0")
    if changes := [line for line in found if line and not _is_cache(line)]:
        raise SystemExit(
            f"saferetry: {repo} is not the unchanged commit {COMMIT[:7]}. Changed or added: "
            + ", ".join(line[3:] for line in changes[:5])
        )


def _is_cache(line: str) -> bool:
    state, path = line[:2], Path(line[3:])
    compiled = path.parent.name == "__pycache__" and path.suffix == ".pyc"
    return state in ("!!", "??") and (compiled or path.parts[0] == ".pytest_cache")


def out_file(theirs: list[str], repo: Path) -> Path:
    """Their default is a file inside the checkout, which would then no longer be unchanged."""
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    options.add_argument("--out", type=Path)
    file: Path | None = options.parse_known_args(theirs)[0].out
    if file is None:
        raise SystemExit("saferetry: name a file of its own with --out")
    if file.resolve().is_relative_to(repo.resolve()):
        raise SystemExit(f"saferetry: --out {file} is inside the checkout of the benchmark. Take a file elsewhere")
    return file


def put_in_front(run: Any, which: dict[str, Any]) -> None:
    """Three names in their module: the environment, the function that makes one run, and the scripted
    policies. A model goes through their agent loop as before."""
    from measurements.saferetry.guard import guarded

    here = threading.local()
    run.Env = guarded(run.Env, lambda env: setattr(here, "env", env))
    run.one_run = _recorded(run.one_run, here, which)
    run.POLICIES = {name: _until_it_cannot_read(policy) for name, policy in run.POLICIES.items()}


def _recorded(
    one_run: Callable[..., dict[str, Any]], here: Any, which: dict[str, Any]
) -> Callable[..., dict[str, Any]]:
    """Adds what PlotArmor did, and the behavior of the agent alone: their statistics count every call, and
    some of them are now PlotArmor's lookups."""

    def run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        from saferetry.oracle import behavior

        try:
            record = one_run(*args, **kwargs)
            alone = copy.copy(here.env)
            alone.calls = [call for call in alone.calls if call.get("by") != "plotarmor"]
            did = {**which, **here.env.plotarmor_record(), "agent_alone": behavior(alone)}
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


def _keep_apart(file: Path, which: dict[str, Any]) -> None:
    """Runs with and without PlotArmor have the same keys, so in one file the second would be skipped. And a
    file that goes on with another PlotArmor would show the mix of both as one result. `which` is empty for
    runs without PlotArmor."""
    if file.exists():
        with file.open(encoding="utf-8") as lines:
            for record in map(json.loads, filter(str.strip, lines)):
                if not which:
                    if "plotarmor" in record:
                        raise SystemExit(f"saferetry: {file} holds runs with PlotArmor. Take another file")
                    continue
                if "plotarmor" not in record:
                    raise SystemExit(f"saferetry: {file} holds runs without PlotArmor. Take another file")
                if record["plotarmor"].get("trees") != which["trees"]:
                    raise SystemExit(
                        f"saferetry: {file} holds runs of another PlotArmor, or does not say of which. Take another file"
                    )


def product() -> dict[str, Any]:
    """Which PlotArmor runs: the commit, and the git tree of each part as it is on the disk now, with every
    change that is not committed. `git rev-parse COMMIT:src/plotarmor/shield` gives the same for a commit."""
    import plotarmor

    # The bridge imports PlotArmor before this script does, and PYTHONPATH may lead it to another checkout.
    if (loaded := Path(plotarmor.__file__).resolve().parent) != ROOT / "src" / "plotarmor":
        raise SystemExit(f"saferetry: PlotArmor comes from {loaded}, not from {ROOT}. Set PYTHONPATH to {ROOT / 'src'}")

    def git(*args: str, **env: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True, env={**os.environ, **env}
        )
        return done.stdout.strip()

    with tempfile.TemporaryDirectory() as folder:  # an index of our own, so that nothing gets staged
        index = {"GIT_INDEX_FILE": str(Path(folder, "index"))}
        git("read-tree", "HEAD", **index)
        git("add", "--all", "--", PRODUCT[-1], **index)
        now = git("write-tree", **index)
    trees = {part: git("rev-parse", f"{now}:{part}") for part in PRODUCT}
    return {"commit": git("rev-parse", "HEAD") + ("+changes" if git("status", "--porcelain") else ""), "trees": trees}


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
    return "\n".join(
        "  ".join(text.ljust(width) for text, width in zip(row, widths, strict=True)).rstrip() for row in rows
    )


if __name__ == "__main__":
    sys.exit(main())
