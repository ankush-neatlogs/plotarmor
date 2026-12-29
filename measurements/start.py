"""Start both sides of a committed plan at the same time: without PlotArmor, and ten seconds later with it.

    python -m measurements.start BENCHMARK MODEL --ext FOLDER --plans FILE --try     # the small trial first
    python -m measurements.start BENCHMARK MODEL --ext FOLDER --plans FILE           # all of it
    python -m measurements.start BENCHMARK MODEL --ext FOLDER --show                 # starts nothing

FILE is measurements/plans.json of a later commit, with the pin. The pinned commit cannot hold its own name, so
its own plans.json is still open, and an open plan starts nothing. Apart from the pin the two must be the same.

FOLDER holds the checkouts of the benchmarks and gets the runs. It costs money: docs/second-shield-runs.md has
the order and the rules. The same command goes on where a run stopped. At the time that the plan names, both sides are
stopped. Keys: OPENROUTER_API_KEY, and
GATEWAY_API_KEY for GPT-6.3 Astra.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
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

from measurements import checkout, plans, rerun_manifest
from measurements.plans import Plan

ROOT = Path(__file__).resolve().parents[1]
PROXY = "http://127.0.0.1:18765/v1"
KEYS = {"openrouter": "OPENROUTER_API_KEY", "responses": "GATEWAY_API_KEY"}
TRY_CAPS = {"astra": 200, "deepseek-1214": 2}  # for a trial that has a ledger of its own
LOCKS = {"openrouter": "openrouter.lock", "responses": "astra-gateway.lock"}
STOPPED = 124  # the code of a side that was not started, or not to its end
END_S = 20.0  # to finish in order, before it is killed
APART_S = 10  # the first side makes and binds the folder that both share


def _stable_commands(work: Sides) -> dict[str, list[list[str]]]:
    """Keep temp model-config paths out of the resume binding."""
    found: dict[str, list[list[str]]] = {}
    for side, commands in (("raw", work.raw), ("guard", work.guard)):
        found[side] = []
        for command in commands:
            arguments = list(command.arguments)
            if "--config" in arguments:
                index = arguments.index("--config")
                if index + 1 < len(arguments):
                    arguments[index + 1] = "PINNED_MODEL_CONFIG"
            found[side].append(arguments)
    return found


def _ledger_paths(work: Sides, benchmark: str, model: str) -> dict[str, Path]:
    """Resolve every ledger selected by the command without starting a child."""
    paths: dict[str, Path] = {}
    commands = [*work.raw, *work.guard]
    if benchmark == "tau2":
        for command in commands:
            folder = Path(command.arguments[command.arguments.index("--ledgers") + 1])
            caps = [part.split("=", 1)[0] for part in command.arguments if "=" in part and part.split("=", 1)[0] in {model, "deepseek-1214", "astra"}]
            for name in sorted(set(caps)):
                paths[f"{name}:{folder}"] = folder / f"{name}.jsonl"
        return paths
    if benchmark == "acid_bench":
        for command in commands:
            if "--ledger" in command.arguments:
                paths["acid"] = Path(command.arguments[command.arguments.index("--ledger") + 1])
            else:
                bench = Path(command.arguments[command.arguments.index("--bench") + 1])
                paths["acid"] = bench / "runs" / f"{model}.ledger.jsonl"
        return paths
    for command in commands:
        if "--ledger" in command.arguments:
            paths["saferetry"] = Path(command.arguments[command.arguments.index("--ledger") + 1])
        else:
            out = Path(command.arguments[command.arguments.index("--out") + 1])
            folder = out.resolve().parent
            paths["saferetry"] = folder.with_name(f"{folder.name}.ledger.jsonl")
    return paths


def _manifest_inputs(
    plan: Plan, product: Mapping[str, Any], work: Sides, content: bytes, trial: bool
) -> tuple[dict[str, Any], dict[str, Path]]:
    about = plans.models()[plan.model]
    external = {"benchmark_commit": plan.settings["commit"]}
    for key in ("tau_tree_sha256", "overlays_sha256", "runs_sha256"):
        if key in plan.settings:
            external[key] = plan.settings[key]
    immutable = {
        "plan_sha256": hashlib.sha256(content).hexdigest(),
        "external": external,
        "plotarmor": product,
        "selection": {
            "benchmark": plan.benchmark,
            "model": plan.model,
            "trial": trial,
            "plan": plan.own,
            "commands": _stable_commands(work),
        },
        "declarations": {
            plan.benchmark: {
                "version": str(plan.settings["declarations"]),
                "sha256": plan.settings["declarations_sha256"],
            }
        },
        "model": about,
        "provider": {"route": about["route"], "model": about["model"], "fixed": about.get("fixed", {})},
        "caps": plan.own.get("caps_usd", {}),
        "ledgers": {},
    }
    ledgers = _ledger_paths(work, plan.benchmark, plan.model)
    caps = dict(plan.own.get("caps_usd", {}))
    for command in [*work.raw, *work.guard]:
        if "--cap-usd" in command.arguments:
            caps[plan.model] = float(command.arguments[command.arguments.index("--cap-usd") + 1])
        for part in command.arguments:
            if "=" in part and part.split("=", 1)[0] in caps:
                caps[part.split("=", 1)[0]] = float(part.split("=", 1)[1])
    immutable["caps"] = caps
    immutable["ledgers"] = {key: str(path.resolve()) for key, path in ledgers.items()}
    return immutable, ledgers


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


def sides(plan: Plan, ext: Path, config: Path, trial: bool = False) -> Sides:
    make = {"saferetry": _saferetry, "acid_bench": _acid_bench, "tau2": _tau2}[plan.benchmark]
    return make(plan, ext, config, trial)


def _saferetry(plan: Plan, ext: Path, config: Path, trial: bool) -> Sides:
    about, folder = plans.models()[plan.model], ext / plan.own["folder"]
    python, cap = str(ext / "saferetry/venv/bin/python"), str(plan.own["caps_usd"][plan.model])

    def side(name: str, *guard: str) -> list[Command]:
        run = ["measurements/saferetry/run.py", "--repo", str(ext / "saferetry/repo"), *guard]
        rest = ["--conditions", *plan.settings["conditions"], "--workers", str(plan.own["at_a_time"])]
        rest += ["--out", str(folder / f"{name}.jsonl"), *(["--tasks", "A1-V,A1-U"] if trial else [])]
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
        bridge += ["--max-output", str(about["max_output"])]
        arguments = [python, *bridge, *run, "--config", str(config), "--base-url", PROXY, *rest]
        return [Command(arguments, {"OPENAI_API_KEY": KEYS["responses"]})]

    return Sides(side("raw"), side("guard", "--guard"))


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


def start(
    work: Sides,
    logs: Path,
    name: str,
    stop_at: datetime | None = None,
    plan_sha256: str = "",
    manifest: rerun_manifest.Manifest | None = None,
    manifest_path: Path | None = None,
    manifest_immutable: Mapping[str, Any] | None = None,
    manifest_ledgers: Mapping[str, Path] | None = None,
) -> int:
    """Both sides to their end, or to `stop_at`. If one side ends with anything but 0, the other one is ended
    too: half a comparison is no result, and costs money. 0 only if every command of both ended with 0."""

    def over() -> bool:
        return stop_at is not None and datetime.now(timezone.utc) >= stop_at

    if manifest is None and manifest_path is not None and manifest_immutable is not None:
        rerun_manifest.validate_ledgers(manifest_ledgers or {}, resume=manifest_path.exists())
        manifest = rerun_manifest.Manifest.prepare(manifest_path, manifest_immutable, {"raw": work.raw, "guard": work.guard})

    if over():
        print("STOPPED: the time of this plan is over. Nothing was started.", flush=True)
        if manifest is not None:
            manifest.stop("the time of this plan is over")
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
        codes[side] = 0
        try:
            for number, command in enumerate(commands):
                unit = f"{side}:{number}"
                if manifest is not None and unit not in manifest.pending():
                    continue
                with starting, log.open("a", encoding="utf-8") as file:
                    if stopped.is_set() or over():
                        return
                    if manifest is not None:
                        manifest.begin(unit)
                    child_environment = environment(command) | {plans.SHA256: plan_sha256}
                    if manifest is not None:
                        child_environment |= rerun_manifest.bound_environment(manifest, unit)
                    # A group of its own, so that a stop reaches everything that the runner has started.
                    running[side] = subprocess.Popen(
                        command.arguments,
                        cwd=command.folder,
                        env=child_environment,
                        stdout=file,
                        stderr=file,
                        start_new_session=True,
                    )
                ended = running[side].wait()
                if manifest is not None:
                    manifest.finish(unit, ended)
                if ended:
                    codes[side] = ended
                    return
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
    if manifest is not None and manifest.pending():
        reason = "the time of this plan is over" if over() else "a benchmark side stopped before completion"
        manifest.stop(reason)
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
def alone(ext: Path, route: str) -> Iterator[None]:
    """One comparison at a time for each provider: with 8 requests at a time the gateway of Astra worked, and
    with 20 it did not. Another run through the same provider can take the same file."""
    ext.mkdir(parents=True, exist_ok=True)
    with (ext / LOCKS[route]).open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(
                f"start: another run holds {ext / LOCKS[route]}. Wait for its end. Nothing was started."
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


def _without_pin(content: bytes) -> Any:
    data = json.loads(content)
    for name in ("commit", "shield_tree"):
        data["shields"]["second"].pop(name)
    return data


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
    parser.add_argument("--show", action="store_true", help="say what would be started, and start nothing")
    args = parser.parse_args(argv)
    try:
        content = args.plans.read_bytes()  # once: what is checked is what is started
        ours = [
            p for p in plans.read(content) if (p.benchmark, p.model, p.first) == (args.benchmark, args.model, False)
        ]
        same = _without_pin(content) == _without_pin(plans.FILE.read_bytes())
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(f"cannot read the plan in {args.plans}: {error}")
    if not ours:
        parser.error(f"no plan for {args.model} on {args.benchmark} with the second Shield")
    (plan,) = ours
    product = checkout.product(ROOT, "start")
    refused = _why_not(plan, product, same)
    with tempfile.TemporaryDirectory() as made:
        config = Path(made, "models.json")
        config.write_text(json.dumps({"models": [plan.own.get("config")]}), encoding="utf-8")
        work = sides(plan, args.ext.resolve(), config, args.trial)
        about = f"{plan.benchmark}, {plan.title}, PlotArmor {product['commit']}{', trial' if args.trial else ''}"
        sha256 = hashlib.sha256(content).hexdigest()
        if args.show:
            print(f"SHOW ONLY, nothing is started. {about}")
            if refused:
                print(f"{refused} A start would be refused.")
            for name, commands in (("raw", work.raw), ("guard", work.guard)):
                for command in commands:
                    print(f"{name}: in {command.folder}: {shlex.join(command.arguments)}")
            return 0
        if refused:
            parser.error(f"{refused} Nothing was started.")
        print(f"{about}, plan file {sha256}", flush=True)
        if missing := sorted({key for c in (*work.raw, *work.guard) for key in c.keys.values()} - os.environ.keys()):
            parser.error(f"set {' and '.join(missing)}")
        signal.signal(signal.SIGTERM, _interrupt)
        name = f"{plan.benchmark}-{plan.model}{'-try' if args.trial else ''}"
        try:
            immutable, ledgers = _manifest_inputs(plan, product, work, content, args.trial)
            with alone(args.ext.resolve(), plans.models()[plan.model]["route"]):
                return start(
                    work,
                    args.ext.resolve() / "logs",
                    name,
                    plan.stop_at,
                    sha256,
                    manifest_path=rerun_manifest.manifest_path(args.ext.resolve(), name),
                    manifest_immutable=immutable,
                    manifest_ledgers=ledgers,
                )
        except (KeyError, TypeError, ValueError, rerun_manifest.ManifestError) as error:
            parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
