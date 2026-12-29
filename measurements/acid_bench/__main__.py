"""Run ACID-Bench without PlotArmor or with it, and compare. docs/acid-bench.md has the commands.

    python -m measurements.acid_bench run --bench FOLDER --model NAME --repeats 3 --cap-usd 8 [--guard | --both]
    python -m measurements.acid_bench run --bench FOLDER --scripted repeat [--guard | --both]
    python -m measurements.acid_bench report --bench FOLDER NAME...

FOLDER holds the checkout of the benchmark as `repo`, its Python environment as `env`, and gets `runs`.
A model needs its key in OPENAI_API_KEY. The key stays in this process (relay.py).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import lzma
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from itertools import product
from pathlib import Path
from typing import Any

from measurements import checkout, plans, rerun_manifest
from measurements.acid_bench.agents import HABITS
from measurements.acid_bench.attempts import STOPPED, completed, set_aside
from measurements.acid_bench.declarations import VERSION
from measurements.acid_bench.grade import row_of, without_plotarmor, written_twice
from measurements.acid_bench.relay import Relay, openrouter, responses
from measurements.acid_bench.report import COMMIT, read_repeat, report, selection
from measurements.responses_bridge import CapReached, Ledger, bind_run, budget_object, exact_price

ROOT = Path(__file__).resolve().parents[2]
TAU_TREE = "e8eeeec5edc93ae548159a5223a5ccb3af39c1024f76c7eebb807be7848c06c7"
OVERLAYS = "configs/task_overlays/acid-tau-clarifications-v1.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run_ = commands.add_parser("run")
    run_.add_argument("--bench", type=Path, required=True)
    who = run_.add_mutually_exclusive_group(required=True)
    who.add_argument("--model", choices=[name for name in _models() if name != "about"])
    who.add_argument("--scripted", choices=list(HABITS))
    arms = run_.add_mutually_exclusive_group()
    arms.add_argument("--guard", action="store_true", help="with PlotArmor. Otherwise without")
    arms.add_argument("--both", action="store_true", help="each repeat without PlotArmor and then with it")
    run_.add_argument("--repeats", type=int, default=1)
    run_.add_argument("--workers", type=int, default=4)
    run_.add_argument("--scenarios", nargs="+", help="only these, by their id. They are kept apart, as NAME-try")
    run_.add_argument("--cap-usd", type=exact_price, help="stop before a request that could pass this, at list prices")
    run_.add_argument("--ledger", type=Path, help="what was spent. Runs with the same file share the cap")
    run_.add_argument("--prices", type=exact_price, nargs=2, metavar=("IN", "OUT"), help="for a model without them in models.json")
    run_.add_argument("--base-url", help="of the server that speaks the Responses API")
    show = commands.add_parser("report")
    show.add_argument("--bench", type=Path, required=True)
    show.add_argument("names", nargs="+", help="a model, or scripted-HABIT")
    args = parser.parse_args()
    if args.command == "report":
        print(report(args.bench / "runs", args.names))
    else:
        command = ["-m", "measurements.acid_bench", *sys.argv[1:]]
        rerun_manifest.require_bound("acid_bench", command)
        run(args, command)


def run(args: argparse.Namespace, command: Sequence[Any] | None = None) -> None:
    rerun_manifest.require_bound(
        "acid_bench", command or ["-m", "measurements.acid_bench", *sys.argv[1:]]
    )
    bench = args.bench.resolve()
    check_checkout(bench / "repo")
    checkout.read_no_caches()
    ours = _ours()
    name = (args.model or f"scripted-{args.scripted}") + ("-try" if args.scenarios else "")
    spec = _models()[args.model] if args.model else {"model": "scripted", "route": "openrouter"}
    if args.repeats < 1:
        raise SystemExit("Give at least one repeat.")
    if args.scenarios and len(set(args.scenarios)) != len(args.scenarios):
        raise SystemExit("Give each scenario only once.")
    # The upstream suite reuses partial logs. Check even the other arm before opening a paid relay.
    root = bench / "runs" / name
    for existing in root.glob("*/r[0-9]*"):
        if existing.is_dir() and selection(existing) != args.scenarios:
            raise SystemExit(
                f"Different scenario selection in {existing}. Use the original list or a separate --bench."
            )
    for models in root.glob("*/r[0-9]*/models.json"):
        (old,) = json.loads(models.read_text(encoding="utf-8"))
        about = old["metadata"]["plotarmor"]
        if {name: about.get(name) for name in ours} != ours:
            raise SystemExit(f"{models.parent} holds runs of PlotArmor {about.get('commit')}. Use a new folder for --bench.")
    pending = []
    for repeat, guard in product(range(1, args.repeats + 1), (False, True) if args.both else (args.guard,)):
        arm = f"guard-v{VERSION}" if guard else "plain"
        out = root / arm / f"r{repeat}"
        if (out / "rows.jsonl").exists():
            read_repeat(out, bench)
            print(f"{out} is done")
        else:
            pending.append((out, f"{name}-{arm}-r{repeat}", guard))
    if not pending:
        return
    with _relay(args, spec, root) as relay:
        for out, label, guard in pending:
            print(f"{out} ...", flush=True)
            _one_repeat(bench, out, label, guard, args, spec, relay, ours)
            read_repeat(out, bench)


def check_checkout(repo: Path) -> None:
    """Their code as published, with their Tau-Bench as their own script makes it."""
    checkout.unchanged(repo, COMMIT, "acid", made=("tau-bench",))
    made = subprocess.run(
        [sys.executable, "-I", str(repo / "scripts/bootstrap_tau_bench.py"), "--tau-root", str(repo / "tau-bench")],
        capture_output=True,
        text=True,
    )
    if made.returncode or json.loads(made.stdout)["tau_tree_sha256"] != TAU_TREE:
        raise SystemExit(f"Tau-Bench in {repo} is not the published one:\n{made.stdout}{made.stderr}")


@contextlib.contextmanager
def _relay(args: argparse.Namespace, spec: Mapping[str, Any], root: Path) -> Iterator[Relay | None]:
    if args.scripted:
        yield None
        return
    key = os.environ.get("OPENAI_API_KEY", "")
    if args.prices and spec["route"] == "openrouter":
        raise SystemExit("OpenRouter uses the pinned prices. Remove --prices.")
    price_in, price_out = args.prices or (spec["price_in"], spec["price_out"])
    if not key or args.cap_usd is None or price_in is None or price_out is None:
        raise SystemExit("A model needs a key in OPENAI_API_KEY, --cap-usd, and its prices in models.json or --prices.")
    try:
        ledger = Ledger(
            args.ledger or args.bench / "runs" / f"{args.model}.ledger.jsonl",
            args.cap_usd,
            price_in,
            price_out,
            spec["max_output"],
            model=spec["model"],
        )
        bind_run(root, [ledger])
    except (CapReached, OSError, ValueError) as error:
        raise SystemExit(f"ACID: cannot resume with this budget: {error}") from error
    if spec["route"] == "openrouter":
        send = openrouter(spec["model"], spec["fixed"], key, ledger)
    elif args.base_url:
        send = responses(spec["model"], spec["reasoning"], args.base_url, ledger)
    else:
        raise SystemExit("This model needs --base-url, the address of the server that speaks the Responses API.")
    with Relay(send) as relay:
        yield relay
        print(f"spent at list prices, over all runs of this ledger: ${ledger.spent:.4f}")


def _one_repeat(
    bench: Path,
    out: Path,
    name: str,
    guard: bool,
    args: argparse.Namespace,
    spec: Mapping[str, Any],
    relay: Relay | None,
    ours: Mapping[str, Any],
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    repo, python = bench / "repo", bench / "env" / "bin" / "python"
    shim = out / "python"
    shim.write_text(f'#!/bin/sh\nexec "{python}" -m measurements.acid_bench.inside "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    provider = "openrouter" if spec["route"] == "openrouter" else "openai"
    model = {
        "name": spec["model"],
        "provider": provider,
        "agent_strategy": "tool-calling",
        # The published runs had strict tools. OpenRouter now finds no provider for them at our pins.
        "strict_tools": False,
        "max_concurrency": 1,
        "user_model": "scripted-user",
        "user_provider": "local",
        "metadata": {"plotarmor": {"guard": guard, **ours, "sent_by_relay": dict(spec)}},
        **({"temperature": 0.0} if provider == "openrouter" else {}),
    }
    _write(out / "models.json", [model])
    _write(
        out / "settings.json",
        {
            "repo": str(repo),
            "out": str(out),
            "name": name,
            "overlays": OVERLAYS,
            "scenarios": args.scenarios,
            "workers": args.workers,
        },
    )
    env = _environment(relay, guard, args.scripted)
    set_aside(out)
    _run_suite([python, "-m", "measurements.acid_bench.suite", out / "settings.json"], env, out, relay)
    states = {file.parent.name: json.loads(file.read_text())["status"] for file in out.glob("logs/*/*/acid-suite-status.json")}
    if broken := sorted(scenario for scenario, state in states.items() if state != "completed"):
        raise SystemExit(f"NOT GRADED: {len(broken)} runs did not end, see {out}/logs: {broken}. The same command goes on from here.")
    grade(repo, out, env, python)


def _run_suite(command: list[Any], env: Mapping[str, str], out: Path, relay: Relay | None) -> None:
    """Ends it as soon as the relay sends nothing more, so that the other scenarios are not tried in vain."""
    with subprocess.Popen(command, env=dict(env), cwd=out) as suite:
        try:
            while suite.poll() is None and not (relay and relay.stopped):
                time.sleep(0.2)
        except BaseException:
            # Such as the end of the plan. The suite would call what it was doing a failure of the conversation.
            _write(out / STOPPED, {"reason": "the run was ended from outside"})
            raise
        finally:
            suite.terminate()  # its own handler ends the processes of the scenarios
    if relay and relay.stopped:
        _write(out / STOPPED, {"reason": relay.stopped})
        raise SystemExit(f"STOPPED, not graded. {relay.stopped}\nThe same command goes on from here.")
    if suite.returncode:
        raise SystemExit(f"the suite of the benchmark ended with {suite.returncode}")


def _environment(relay: Relay | None, guard: bool, habit: str | None) -> dict[str, str]:
    """All that the processes of the benchmark get. No key, and no file with one."""
    env = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", "LANG") if name in os.environ}
    env |= {
        "PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'src'}",
        **{name: os.environ[name] for name in checkout.NO_CACHES if name in os.environ},
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",  # otherwise litellm loads a price list from the internet
        "ACID_BENCH_ENV_FILE": os.devnull,
        "ACID_GUARD": "1" if guard else "0",
    }
    if habit:
        env["ACID_HABIT"] = habit
    if relay:
        env |= {f"{name}_API_KEY": relay.word for name in ("OPENROUTER", "OPENAI")}
        env |= {"OPENROUTER_API_BASE": relay.url, "OPENAI_BASE_URL": relay.url}
    return env


def grade(repo: Path, out: Path, env: Mapping[str, str], python: Path) -> None:
    """Their grading script on the traces, and again on the traces without PlotArmor's own reads."""
    own, logs = out / "agent-only", out / "agent-only-logs"
    notes: dict[str, list[dict[str, Any]]] = {}
    twice: dict[str, list[str]] = {}
    for trace in sorted(out.glob("traces/*/*/*.json")):
        scenario = trace.parts[-3]
        file = trace.with_suffix(".plotarmor.jsonl")
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
        notes[scenario] = [json.loads(line) for line in lines]
        content = json.loads(trace.read_text(encoding="utf-8"))
        twice[scenario] = written_twice(content["steps"])
        hit = {step["step_id"] for step in content["steps"] if step["injected_fault"]}
        for note in notes[scenario]:
            note["fault"] = note.get("step") in hit
        reads = {note["step"] for note in notes[scenario] if note.get("caller") == "plotarmor"}
        target = own / trace.relative_to(out / "traces")
        target.parent.mkdir(parents=True, exist_ok=True)
        _write(target, without_plotarmor(content, reads))
    # Their status file names the first traces, so the second grading gets the results without it. It would then
    # take a try that the provider broke for a part of the run, so it gets only the one that was completed.
    for result in map(completed, sorted(out.glob("logs/*/*"))):
        target = logs / result.relative_to(out / "logs")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(result, target)
    graded = {}
    for label, traces, tau in (("official", out / "traces", out / "logs"), ("agent_only", own, logs)):
        command = [python, repo / "scripts/evaluate_acid_traces.py", "--models-config", out / "models.json"]
        command += ["--trace-dir", traces, "--tau-log-dir", tau, "--results-dir", out / f"graded-{label}"]
        subprocess.run(command, env=dict(env), cwd=out, check=True, stdout=subprocess.DEVNULL)
        graded[label] = _graded(out / f"graded-{label}")
    with (out / "rows.jsonl.part").open("w", encoding="utf-8") as file:
        for scenario, official in sorted(graded["official"].items()):
            if official.get("trace_path"):
                own_labels = graded["agent_only"][scenario]
                row = row_of(scenario, official, own_labels, notes[scenario], _usage(out, scenario), twice[scenario])
                file.write(json.dumps(row) + "\n")
    shutil.rmtree(own)
    shutil.rmtree(logs)
    for trace in out.glob("traces/*/*/*.json"):  # up to 400 MB each, and most of it says the same again
        with trace.open("rb") as big, lzma.open(f"{trace}.xz", "wb", preset=1) as small:
            shutil.copyfileobj(big, small, 1 << 20)
        trace.unlink()
    (out / "rows.jsonl.part").rename(out / "rows.jsonl")


def _graded(folder: Path) -> dict[str, dict[str, Any]]:
    results = [json.loads(file.read_text(encoding="utf-8")) for file in folder.glob("*/**/*-result.json")]
    return {result["scenario_id"]: result for result in results}


def _usage(out: Path, scenario: str) -> list[dict[str, Any]]:
    (folder,) = out.glob(f"logs/*/{scenario}")
    rows = json.loads(completed(folder).read_text(encoding="utf-8"))
    return [record.get("usage") or {} for row in rows for record in row["info"].get("agent_usage_records") or ()]


def _ours() -> dict[str, Any]:
    declared = (Path(__file__).parent / "declarations.py").read_bytes()
    plan = os.environ.get(plans.SHA256)
    return {**checkout.product(ROOT, "acid"), "plan_sha256": plan, "declarations": VERSION, "declarations_sha256": hashlib.sha256(declared).hexdigest()}


def _models() -> dict[str, Any]:
    return budget_object((Path(__file__).parent / "models.json").read_text(encoding="utf-8"))


def _write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


if __name__ == "__main__":
    main()
