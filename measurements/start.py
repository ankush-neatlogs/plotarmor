"""Start both sides of a committed plan at the same time: without PlotArmor, and ten seconds later with it.

    python -m measurements.start BENCHMARK MODEL --ext FOLDER --plans FILE --try     # the small trial first
    python -m measurements.start BENCHMARK MODEL --ext FOLDER --plans FILE           # all of it
    python -m measurements.start BENCHMARK MODEL --ext FOLDER --show                 # starts nothing

FILE is measurements/plans.json of a later commit, with the pin. The pinned commit cannot hold its own name, so
its own plans.json is still open, and an open plan starts nothing. Apart from the pin the two must be the same.

FOLDER holds the checkouts of the benchmarks and gets the runs. It costs money: docs/second-shield-runs.md has
the order and the rules. The same command goes on where a run stopped. At the time that the plan names, both sides are
stopped. Keys: OPENROUTER_API_KEY, GEMINI_API_KEY for the two released Flash Lite models, and
GATEWAY_API_KEY for GPT-6.3 Astra.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from measurements import checkout, plans
from measurements.plans import Plan

ROOT = Path(__file__).resolve().parents[1]
PROXY = "http://127.0.0.1:18765/v1"
KEYS = {"openrouter": "OPENROUTER_API_KEY", "responses": "GATEWAY_API_KEY", "google": "GEMINI_API_KEY"}
TRY_CAPS = {"astra": 200, "deepseek-1214": 2, "haiku": 1}  # for a trial that has a ledger of its own
LOCKS = {"openrouter": "openrouter-{model}-{benchmark}.lock", "responses": "astra-gateway.lock"}
STOPPED = 124  # the code of a side that was not started, or not to its end
END_S = 20.0  # to finish in order, before it is killed
APART_S = 10  # the first side makes and binds the folder that both share


@dataclass(frozen=True)
class Command:
    arguments: list[str]
    keys: Mapping[str, str]  # the name that the runner reads -> the name of ours
    folder: Path = ROOT


@dataclass(frozen=True)
class Sides:
    raw: list[Command]  # one after the other
    guard: list[Command]
    links: Mapping[Path, Path] = field(default_factory=dict)  # made before


def sides(
    plan: Plan, ext: Path, config: Path, trial: bool = False, *, ledgers: Path | None = None, rehearsal: bool = False,
) -> Sides:
    if plan.benchmark == "saferetry":
        return _saferetry(plan, ext, config, trial, ledgers=ledgers, rehearsal=rehearsal)
    make = {"acid_bench": _acid_bench, "tau2": _tau2}[plan.benchmark]
    return make(plan, ext, config, trial)


def _saferetry(
    plan: Plan, ext: Path, config: Path, trial: bool, *, ledgers: Path | None = None, rehearsal: bool = False,
) -> Sides:
    about, folder = plans.models()[plan.model], ext / plan.own["folder"]
    if rehearsal:
        folder = folder.with_name(f"{folder.name}-rehearsal")
    python, cap = str(ext / "saferetry/venv/bin/python"), str(plan.own["caps_usd"][plan.model])

    def side(name: str, *guard: str) -> list[Command]:
        run = ["measurements/saferetry/run.py", "--repo", str(ext / "saferetry/repo"), *guard]
        if plan.declarations != plan.settings["declarations"]:
            run += ["--declarations", plan.declarations]
        rest = ["--conditions", *plan.settings["conditions"], "--workers", str(plan.own["at_a_time"])]
        rest += ["--out", str(folder / f"{name}.jsonl"), *(["--tasks", "A1-V,A1-U"] if trial else [])]
        if about["route"] == "google":
            ledger = (ledgers or ext / "google-ledgers") / f"saferetry-{plan.model}.jsonl"
            if rehearsal:
                run += ["--rehearse"]
            arguments = [python, *run, "--model", plan.model, "--cap-usd", cap, "--ledger", str(ledger), *rest]
            return [Command(arguments, {} if rehearsal else {KEYS["google"]: KEYS["google"]})]
        if about["route"] == "openrouter":
            arguments = [python, *run, "--model", plan.model, "--cap-usd", cap, *rest]
            return [Command(arguments, {"OPENROUTER_API_KEY": KEYS["openrouter"]})]
        bridge = [
            "-m",
            "measurements.responses_bridge",
            "--model",
            about["model"],
            "--ledger",
            f"{folder}.ledger.jsonl",
        ]
        bridge += ["--cap-usd", cap, "--price-in", str(about["price_in"]), "--price-out", str(about["price_out"])]
        bridge += ["--max-output", str(about["max_output"]), "--run", str(folder)]
        arguments = [python, *bridge, *run, "--config", str(config), "--base-url", PROXY, *rest]
        return [Command(arguments, {"OPENAI_API_KEY": KEYS["responses"]})]

    return (
        Sides([], side(f"{plan.own.get('guard_file', 'guard-2')}{'-try' if trial else ''}", "--guard"))
        if plan.guard_only
        else Sides(side("raw"), side("guard", "--guard"))
    )


def _acid_bench(plan: Plan, ext: Path, config: Path, trial: bool) -> Sides:
    about, bench = plans.models()[plan.model], ext / plan.own["folder"]

    def side(*guard: str) -> list[Command]:
        arguments = [
            str(ext / "acid-bench/env/bin/python"),
            "-m",
            "measurements.acid_bench",
            "run",
            "--bench",
            str(bench),
        ]
        arguments += ["--model", plan.model, "--cap-usd", str(plan.own["caps_usd"][plan.model])]
        arguments += ["--workers", str(plan.own["at_a_time"]), *guard]
        if about["route"] == "responses":
            arguments += ["--prices", str(about["price_in"]), str(about["price_out"]), "--base-url", PROXY]
        if trial:
            arguments += ["--scenarios", "A-01-partial-commit-cancel-then-return"]
        else:
            arguments += ["--repeats", str(plan.settings["repeats"])]
        return [Command(arguments, {"OPENAI_API_KEY": KEYS[about["route"]]})]

    return Sides(side(), side("--guard"), {bench / name: ext / "acid-bench" / name for name in ("repo", "env")})


def _tau2(plan: Plan, ext: Path, config: Path, trial: bool) -> Sides:
    known, code = plans.models(), ROOT / "measurements/tau2"
    about, repo, python = known[plan.model], ext / "tau2/repo", str(ext / "tau2/env/bin/python")
    out = ext / (plan.own["folder"] + ("-try" if trial else ""))
    caps = {name: TRY_CAPS[name] if trial else cap for name, cap in plan.own["caps_usd"].items()}
    ways = {known[name]["route"] for name in caps}

    def one(domain: str, name: str, *guard: str) -> Command:
        arguments = [python, str(code / "gate.py"), "--ledgers", str(out / "ledgers")]
        arguments += [part for name_, cap in caps.items() for part in ("--cap", f"{name_}={cap}")]
        arguments += ["--responses-url", PROXY] if "responses" in ways else []
        arguments += ["--", python, str(code / "run.py"), "--repo", str(repo), "--out", str(out), *guard]
        arguments += ["--declarations", plan.settings["declarations"], "--chosen", "0.01" if trial else "1", "run"]
        agent = f"{'openai' if about['route'] == 'responses' else 'openrouter'}/{about['model']}"
        arguments += ["--domain", domain, "--agent-llm", agent, "--agent-llm-args", json.dumps(plan.own["agent_args"])]
        arguments += ["--user-llm", f"openrouter/{plan.settings['customer']}"]
        arguments += ["--user-llm-args", json.dumps(plan.settings["customer_args"])]
        arguments += [
            "--num-trials",
            "1" if trial else str(plan.settings["trials"]),
            "--seed",
            str(plan.settings["seed"]),
        ]
        arguments += ["--max-concurrency", str(plan.own["at_a_time"]), "--auto-resume", "--save-to", f"{domain}-{name}"]
        keys = {"openrouter": "OPENROUTER_API_KEY", "responses": "OPENAI_API_KEY"}
        return Command(arguments, {keys[way]: KEYS[way] for way in ways}, repo)

    domains = list(plan.settings["tasks"])
    return Sides([one(d, "raw") for d in domains], [one(d, "guard", "--guard") for d in domains])


def start(work: Sides, logs: Path, name: str, stop_at: datetime | None = None, plan_sha256: str = "") -> int:
    """Both sides to their end, or to `stop_at`. If one side ends with anything but 0, the other one is ended
    too: half a comparison is no result, and costs money. 0 only if every command of both ended with 0."""

    if plan_sha256 and (not plans.HASH.fullmatch(plan_sha256) or plan_sha256 == "0" * 64):
        print("STOPPED: invalid plan hash. Nothing was started.", flush=True)
        return STOPPED

    def over() -> bool:
        return stop_at is not None and datetime.now(timezone.utc) >= stop_at

    if over():
        print("STOPPED: the time of this plan is over. Nothing was started.", flush=True)
        return STOPPED
    for link, target in work.links.items():
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.exists():
            link.symlink_to(target, target_is_directory=True)
    logs.mkdir(parents=True, exist_ok=True)
    codes: dict[str, int] = {}
    running: dict[str, subprocess.Popen[bytes]] = {}
    stopped, starting = threading.Event(), threading.Lock()

    def run(side: str, commands: Sequence[Command]) -> None:
        log = logs / f"{name}-{side}.log"
        codes[side] = STOPPED  # until all of its commands have ended well
        try:
            for command in commands:
                with starting, log.open("a", encoding="utf-8") as file:
                    if stopped.is_set() or over():
                        return
                    # A group of its own, so that a stop reaches everything that the runner has started.
                    running[side] = subprocess.Popen(
                        command.arguments,
                        cwd=command.folder,
                        env=environment(command) | {plans.SHA256: plan_sha256},
                        stdout=file,
                        stderr=file,
                        start_new_session=True,
                    )
                if ended := running[side].wait():
                    codes[side] = ended
                    return
            codes[side] = 0
        finally:
            if codes[side]:
                stopped.set()
            print(f"{side}: ended with {codes[side]}. Read {log}", flush=True)

    threads = [threading.Thread(target=run, args=each) for each in (("raw", work.raw), ("guard", work.guard))]
    try:
        for number, thread in enumerate(threads):
            if not stopped.wait(APART_S if number else 0):
                thread.start()
        while any(thread.is_alive() for thread in threads) and not stopped.wait(0.5):
            if over():
                print("STOPPED: this is the end of the plan. What is not finished is no result.", flush=True)
                break
        if stopped.is_set():
            print(
                "One side did not end well, so the other one is ended too. The same command goes on from here.",
                flush=True,
            )
    finally:  # also after Ctrl-C and SIGTERM: a side that goes on alone would go on spending
        with starting:
            stopped.set()
        _end(list(running.values()))
        for thread in threads:
            if thread.ident is not None:
                thread.join()
    return max(abs(codes.get(side, STOPPED)) for side in ("raw", "guard"))


def _end(processes: Sequence[subprocess.Popen[bytes]]) -> None:
    """The whole group of each, and not only the runner: what it had started would go on with its requests."""
    for sign, patience in ((signal.SIGINT, END_S), (signal.SIGKILL, END_S)):
        for process in processes:
            _signal(process, sign)
        until = time.monotonic() + patience
        while any(_signal(process, 0) for process in processes) and time.monotonic() < until:
            time.sleep(0.05)


def _signal(process: subprocess.Popen[bytes], sign: int) -> bool:
    """False if nobody of the group is left. `poll` takes the runner itself away once it has ended."""
    process.poll()
    try:
        os.killpg(process.pid, sign)
    except (ProcessLookupError, PermissionError):  # macOS says the latter of a group that only waits to be taken away
        return False
    return True


@contextlib.contextmanager
def alone(ext: Path, route: str, model: str, benchmark: str) -> Iterator[None]:
    """No comparison twice. Through OpenRouter the benchmarks and models go side by side. Through the gateway of
    Astra only one goes at a time: 8 requests at a time worked, and 20 did not."""
    if route == "google":
        from measurements.benchmark import _alone

        with _alone(route, model, benchmark):
            yield
        return
    ext.mkdir(parents=True, exist_ok=True)
    lock = ext / LOCKS[route].format(model=model, benchmark=benchmark)
    with lock.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(
                f"start: another run holds {lock}. Wait for its end. Nothing was started."
            ) from None
        yield


def environment(command: Command) -> dict[str, str]:
    """No key that the command does not need, and this PlotArmor and no other."""
    ours = {*KEYS.values(), "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
    env = {name: value for name, value in os.environ.items() if name not in ours}
    env |= {name: os.environ[given] for name, given in command.keys.items()}
    return env | {"PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'src'}"}


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


def _why_not(plan: Plan, product: Mapping[str, Any], same: bool) -> str | None:
    commit, shield = product["commit"], product["trees"]["src/plotarmor/shield"]
    if not plan.commits:
        return "NOT PINNED: the plan names no commit of PlotArmor yet. Give the pinned one with --plans."
    if not same:
        return "The plan differs from the one in this checkout in more than the pin."
    if plan.stop_at and datetime.now(timezone.utc) >= plan.stop_at:
        return f"The time of this plan ended at {plan.stop_at.isoformat()}."
    if shield != plan.shield_tree:
        return f"The plan is for the Shield {plan.shield_tree}, and the one on the disk is {shield}."
    if "+changes" in commit:
        return f"{ROOT} has changes that are not committed. Use a clean worktree at the pinned commit."
    if commit not in plan.commits:
        return f"The plan is for PlotArmor {plan.commits[0]}, and this is {commit}."
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("benchmark", choices=("saferetry", "acid_bench", "tau2"))
    parser.add_argument("model")
    parser.add_argument("--ext", type=Path, required=True)
    parser.add_argument("--plans", type=Path, default=plans.FILE)
    parser.add_argument("--try", action="store_true", dest="trial")
    parser.add_argument("--ledgers", type=Path, help="shared Google ledger folder; default: EXT/google-ledgers")
    parser.add_argument("--rehearse", action="store_true", help="SafeRetry Google only: synthetic HTTP answers, never a model result")
    parser.add_argument("--declarations", choices=("1", "2"), help="2: SafeRetry with PlotArmor only, told about totals and jobs")
    parser.add_argument("--show", action="store_true", help="say what would be started, and start nothing")
    args = parser.parse_args(argv)
    try:
        content = args.plans.read_bytes()  # once: what is checked is what is started
        ours = [
            p
            for p in plans.read(content)
            if (p.benchmark, p.model, p.first) == (args.benchmark, args.model, False)
            and (p.declarations == args.declarations if args.declarations else not p.guard_only)
        ]
        here = {(p.benchmark, p.model, p.shield, p.declarations): p.plan_sha256 for p in plans.load()}
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(f"cannot read the plan in {args.plans}: {error}")
    if not ours:
        parser.error(f"no plan for {args.model} on {args.benchmark} with the second Shield")
    (plan,) = ours
    same = here.get((plan.benchmark, plan.model, plan.shield, plan.declarations)) == plan.plan_sha256
    if args.rehearse and (args.benchmark != "saferetry" or plans.models()[plan.model]["route"] != "google"):
        parser.error("--rehearse needs a Google SafeRetry plan")
    product = checkout.product(ROOT, "start")
    refused = _why_not(plan, product, same)
    with tempfile.TemporaryDirectory() as made:
        config = Path(made, "models.json")
        config.write_text(json.dumps({"models": [plan.own.get("config")]}), encoding="utf-8")
        work = sides(plan, args.ext.resolve(), config, args.trial, ledgers=args.ledgers, rehearsal=args.rehearse)
        about = f"{plan.benchmark}, {plan.title}, PlotArmor {product['commit']}{', trial' if args.trial else ''}"
        sha256 = plan.plan_sha256
        if args.show:
            print(f"SHOW ONLY, nothing is started. {about}")
            if refused:
                print(f"{refused} A start would be refused.")
            for name, commands in (("raw", work.raw), ("guard", work.guard)):
                for command in commands:
                    print(f"{name}: in {command.folder}: {shlex.join(command.arguments)}")
            return 0
        if refused and not args.rehearse:
            parser.error(f"{refused} Nothing was started.")
        if args.rehearse:
            print("REHEARSAL ONLY: synthetic answers, no key, no model result.", flush=True)
        print(f"{about}, plan {sha256}", flush=True)
        if missing := sorted({key for c in (*work.raw, *work.guard) for key in c.keys.values()} - os.environ.keys()):
            parser.error(f"set {' and '.join(missing)}")
        signal.signal(signal.SIGTERM, _interrupt)
        name = f"{plan.benchmark}-{plan.model}-d{plan.declarations}{'-try' if args.trial else ''}{'-rehearsal' if args.rehearse else ''}"
        lock = contextlib.nullcontext() if args.rehearse else alone(args.ext.resolve(), plans.models()[plan.model]["route"], plan.model, plan.benchmark)
        with lock:
            return start(work, args.ext.resolve() / "logs", name, plan.stop_at, sha256)


if __name__ == "__main__":
    sys.exit(main())
