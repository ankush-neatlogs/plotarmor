"""Start both sides of a committed plan at the same time: without PlotArmor, and ten seconds later with it.

    python -m measurements.start BENCHMARK MODEL --ext FOLDER --plans FILE --try     # the small trial first
    python -m measurements.start BENCHMARK MODEL --ext FOLDER --plans FILE           # all of it
    python -m measurements.start BENCHMARK MODEL --ext FOLDER --show                 # starts nothing

FILE is measurements/plans.json of a later commit, with the pin. The pinned commit cannot hold its own name, so
its own plans.json is still open, and an open plan starts nothing. Apart from the pin the two must be the same.

FOLDER holds the checkouts of the benchmarks and gets the runs. It costs money: docs/second-shield-runs.md has
the order and the rules. The same command goes on where a run stopped. Keys: OPENROUTER_API_KEY, and
GATEWAY_API_KEY for GPT-6.3 Astra.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from measurements import checkout, plans
from measurements.plans import Plan

ROOT = Path(__file__).resolve().parents[1]
PROXY = "http://127.0.0.1:18765/v1"
KEYS = {"openrouter": "OPENROUTER_API_KEY", "responses": "GATEWAY_API_KEY"}
TRY_CAPS = {"astra": 60, "deepseek-1214": 2}  # for a trial that has a ledger of its own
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


def start(work: Sides, logs: Path, name: str) -> int:
    """Both sides to their end. 0 only if every command of both ended with 0."""
    for link, target in work.links.items():
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.exists():
            link.symlink_to(target, target_is_directory=True)
    logs.mkdir(parents=True, exist_ok=True)
    codes: dict[str, int] = {}

    def run(side: str, commands: Sequence[Command]) -> None:
        log = logs / f"{name}-{side}.log"
        for command in commands:
            with log.open("a", encoding="utf-8") as file:
                ended = subprocess.run(
                    command.arguments, cwd=command.folder, env=environment(command), stdout=file, stderr=file
                )
            codes[side] = ended.returncode
            if ended.returncode:
                break  # what follows would only be refused as well
        print(f"{side}: ended with {codes[side]}. Read {log}", flush=True)

    threads = [threading.Thread(target=run, args=each) for each in (("raw", work.raw), ("guard", work.guard))]
    for number, thread in enumerate(threads):
        time.sleep(APART_S if number else 0)
        thread.start()
    for thread in threads:
        thread.join()
    return max(abs(code) for code in codes.values())


def environment(command: Command) -> dict[str, str]:
    """No key that the command does not need, and this PlotArmor and no other."""
    ours = {*KEYS.values(), "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
    env = {name: value for name, value in os.environ.items() if name not in ours}
    env |= {name: os.environ[given] for name, given in command.keys.items()}
    return env | {"PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'src'}"}


def _without_pin(file: Path) -> Any:
    data = json.loads(file.read_text(encoding="utf-8"))
    data["shields"]["second"].pop("commit")
    return data


def _why_not(plan: Plan, commit: str, same: bool) -> str | None:
    if not plan.commits:
        return "NOT PINNED: the plan names no commit of PlotArmor yet. Give the pinned one with --plans."
    if not same:
        return "The plan differs from the one in this checkout in more than the pin."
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
        ours = [
            p for p in plans.load(args.plans) if (p.benchmark, p.model, p.first) == (args.benchmark, args.model, False)
        ]
        same = _without_pin(args.plans) == _without_pin(plans.FILE)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(f"cannot read the plan in {args.plans}: {error}")
    if not ours:
        parser.error(f"no plan for {args.model} on {args.benchmark} with the second Shield")
    (plan,) = ours
    product = checkout.product(ROOT, "start")
    refused = _why_not(plan, product["commit"], same)
    with tempfile.TemporaryDirectory() as made:
        config = Path(made, "models.json")
        config.write_text(json.dumps({"models": [plan.own.get("config")]}), encoding="utf-8")
        work = sides(plan, args.ext.resolve(), config, args.trial)
        about = f"{plan.benchmark}, {plan.title}, PlotArmor {product['commit']}{', trial' if args.trial else ''}"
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
        print(about, flush=True)
        if missing := sorted({key for c in (*work.raw, *work.guard) for key in c.keys.values()} - os.environ.keys()):
            parser.error(f"set {' and '.join(missing)}")
        return start(work, args.ext.resolve() / "logs", f"{plan.benchmark}-{plan.model}{'-try' if args.trial else ''}")


if __name__ == "__main__":
    sys.exit(main())
