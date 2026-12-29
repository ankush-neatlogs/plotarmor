"""Run SafeRetry-Bench with its own `run.py`, without PlotArmor or with it.

    python measurements/saferetry/run.py --repo CHECKOUT [--guard] --declarations 2 [any option of their run.py]
    OPENROUTER_API_KEY=... python measurements/saferetry/run.py --repo CHECKOUT [--guard] \\
        --model deepseek-1214 --cap-usd 20 --out FOLDER/guard.jsonl [any other option of their run.py]
    python measurements/saferetry/run.py --repo CHECKOUT --table FILE...
    python measurements/saferetry/run.py --repo CHECKOUT --compare RAW GUARD
    python measurements/saferetry/run.py --repo CHECKOUT [--guard] --recorded FILE AGENT

Use the Python of the benchmark's environment. Without `--guard` this is their `run.py` and nothing else.

A pinned chat model is named with `--model` and reached only through gate.py. Google models use
GEMINI_API_KEY and the same signature relay as the broad and full-product benchmarks. For GPT-6.3 Astra, give this
file to `measurements.responses_bridge` in place of their `run.py`. Both decide which model may be called and
what it may cost. The model client is made by the benchmark, in their `run.py`, and nowhere here.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]  # this is run as a script, from any folder

from measurements import checkout, plans  # noqa: E402
from measurements.responses_bridge import exact_price  # noqa: E402
from measurements.saferetry import gate, recorded, report  # noqa: E402
from plotarmor.decision import DECISION_MODEL, DECISION_SET_BEFORE_1, GeminiDecision, StaticDecision  # noqa: E402

COMMIT = "0a0a61da5186bad2d0c6d6ca904bf6160d167ee7"
DECISION_KEY = "PLOTARMOR_DECISION_KEY"
DECISION_CAP_MICROUSD = 1_000_000  # one dollar for one side


def main() -> int:
    parser = argparse.ArgumentParser(prog="saferetry", description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, type=Path, help="a checkout of the benchmark")
    parser.add_argument("--guard", action="store_true", help="put PlotArmor in guard mode in front of the tools")
    parser.add_argument("--declarations", choices=("1", "2"), default="1", help="the SafeRetry declaration version")
    parser.add_argument(
        "--ask-before", choices=("gemini", "static"),
        help="also ask the decision model before each write; `static` always answers yes, asks nobody and costs nothing",
    )
    parser.add_argument("--table", nargs="+", type=Path, metavar="FILE", help="show the labels of finished runs")
    parser.add_argument(
        "--compare", nargs=2, type=Path, metavar=("RAW", "GUARD"), help="compare the finished runs of a committed plan"
    )
    parser.add_argument(
        "--recorded", nargs=2, metavar=("FILE", "AGENT"), help="play recorded conversations again, without a model"
    )
    parser.add_argument("--model", metavar="NAME", help="a pinned model through the OpenRouter or Google gate")
    parser.add_argument("--rehearse", action="store_true", help="Google only: synthetic HTTP answers, no key and no model result")
    parser.add_argument("--cap-usd", type=exact_price, help="nothing is sent that could pass this, at list prices")
    parser.add_argument(
        "--ledger", type=Path, help="what was spent; both sides may share it. Without this: beside the folder of --out"
    )
    ours, theirs = parser.parse_known_args()
    if (ours.model is None) != (ours.cap_usd is None) or (ours.ledger and not ours.model):
        parser.error("--model needs --cap-usd, and --cap-usd and --ledger need --model")
    if ours.rehearse and (ours.model not in gate.GOOGLE_NAMES or ours.recorded or ours.table or ours.compare):
        parser.error("--rehearse needs a released Google model run")
    if ours.declarations != "1" and not ours.guard:
        parser.error("--declarations 2 needs --guard")
    if ours.ask_before and not ours.guard:
        parser.error("--ask-before needs --guard")
    if ours.table:
        print(table(ours.table))
        return 0
    if ours.compare:
        result = report.compare(*ours.compare)
        print(result)
        return int(result.startswith("NOT COMPARED"))
    file = None if ours.recorded else out_file(theirs, ours.repo)
    run = load(ours.repo)
    here = product()
    ask = decision_client(ours.ask_before) if ours.ask_before else None
    if ours.ask_before:
        here = {**here, "ask_before": {"client": ours.ask_before, "model": DECISION_MODEL, "questions": DECISION_SET_BEFORE_1}}
    which = here if ours.guard else {}
    if ours.guard:
        put_in_front(run, which, ours.declarations, ask)
    if ours.recorded:
        print(recorded.play(run, Path(ours.recorded[0]), ours.recorded[1]))
        return 0
    assert file is not None
    _drop_half_a_line(file)
    _keep_apart(file, which, ours.declarations if ours.guard else None)

    def begin() -> int:
        note = {**here, "plan_sha256": os.environ.get(plans.SHA256), "guard": ours.guard}
        if ours.model in gate.GOOGLE_NAMES:
            note.update(ledger=os.environ[gate.LEDGER_ENV], rehearsal=ours.rehearse)
        _note(file, note)
        return int(run.main())

    if ours.model:
        return gate.run(ours.model, ours.cap_usd, ours.ledger, file, theirs, begin, rehearsal=ours.rehearse)
    sys.argv = ["run.py", *theirs]
    return begin()


def decision_client(name: str) -> Any:
    """The key has a name of its own, because the gate takes the keys of the models away from the benchmark."""
    if name == "static":
        return StaticDecision()
    if not os.environ.get(DECISION_KEY):
        raise SystemExit(f"saferetry: set {DECISION_KEY}")
    return GeminiDecision(key_env=DECISION_KEY, max_microusd=DECISION_CAP_MICROUSD)


def load(repo: Path) -> Any:
    """Their `run.py` as a module, from the pinned commit and without a change."""
    checkout.unchanged(repo, COMMIT, "saferetry")
    checkout.read_no_caches()
    sys.path.insert(0, str(repo))
    import run

    return run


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


def put_in_front(run: Any, which: dict[str, Any], version: str = "1", ask: Any = None) -> None:
    """Three names in their module: the environment, the function that makes one run, and the scripted
    policies. A model goes through their agent loop as before."""
    from measurements.saferetry.guard import declaration_module, guarded

    declared = declaration_module(version)
    here = threading.local()
    run.Env = guarded(run.Env, lambda env: setattr(here, "env", env), declared, ask)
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


def _keep_apart(file: Path, which: dict[str, Any], declarations_version: str | None = None) -> None:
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
                if record["plotarmor"].get("ask_before") != which.get("ask_before"):
                    raise SystemExit(f"saferetry: {file} holds runs with another question before a write. Take another file")
                if declarations_version is not None and record["plotarmor"].get("declarations") != declarations_version:
                    raise SystemExit(f"saferetry: {file} holds declarations of another version. Take another file")


def _drop_half_a_line(file: Path) -> None:
    """A run that was stopped while its record was written has not finished, and is made again."""
    if file.exists() and not (data := file.read_bytes()).endswith(b"\n") and data:
        with file.open("r+b") as records:
            records.truncate(data.rfind(b"\n") + 1)


def _note(file: Path, about: dict[str, Any]) -> None:
    """Both sides say which PlotArmor started them. The side without it has no other place for this, and nobody
    can add it later."""
    note = report.started(file)
    if note.exists():
        if json.loads(note.read_text(encoding="utf-8")) != about:
            raise SystemExit(f"saferetry: {file} was started by another PlotArmor. Take another file")
    elif file.exists() and file.stat().st_size:
        raise SystemExit(f"saferetry: {file} does not say which PlotArmor started it. Take another file")
    else:
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps(about), encoding="utf-8")


def product() -> dict[str, Any]:
    return checkout.product(ROOT, "saferetry")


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
