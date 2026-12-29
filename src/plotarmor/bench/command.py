"""`plotarmor bench`: run the benchmark, build its report again, replay a trial, compare two runs.

    plotarmor bench --suite first --subjects raw,guard     run, print the table, write the report
    plotarmor bench report DIR                             build every report file again
    plotarmor bench replay DIR                             grade a trial or a whole run again
    plotarmor bench compare DIR [DIR2]                     before and after, from stored runs
    plotarmor bench lint                                   check every scenario

Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not run.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor import __version__
from plotarmor.bench import bundle, habits, intervals, metrics, replay, report
from plotarmor.bench.cap import Budget
from plotarmor.bench.environment import hardware_class
from plotarmor.bench.graders import RULES_VERSION, grade
from plotarmor.bench.live import RECORDING, live_agent, replayed_agent
from plotarmor.bench.registry import ROOT, Registry, RegistryError
from plotarmor.bench.runner import RUN_SCHEMA, AgentSpec, Plan, run
from plotarmor.contract import ContractError
from plotarmor.models import ModelSettings
from plotarmor.schema import PriceTable, Subject

COMMANDS = ("run", "report", "replay", "compare", "lint")


class Refused(Exception):
    """The command cannot do this. The message is the line for stderr."""


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in COMMANDS:
        args = ["run", *args]  # `plotarmor bench --suite first` runs
    parsed = _parser().parse_args(args)
    try:
        return int(parsed.handler(parsed))
    except (Refused, RegistryError, bundle.BundleError) as error:
        print(f"plotarmor bench: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"plotarmor bench: {error.filename or ''}: {error.strerror or error}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plotarmor bench",
        description="Measure how often an agent does harm without PlotArmor and with it, on the same tasks and the same broken tools.",
        epilog="Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not run.",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    one = commands.add_parser("run", help="run a suite and write the report (the default command)")
    one.add_argument("--suite", default="first", help="default: %(default)s")
    one.add_argument("--subjects", default="raw,guard", help="of raw, observe, guard, full. The first is the baseline. Default: %(default)s")
    one.add_argument("--agents", default="all", help="scripted habits by name, or all. Default: %(default)s")
    one.add_argument("--repeats", type=int, default=2, help="trials for each scenario, agent and subject. Default: %(default)s")
    one.add_argument("--jobs", type=int, default=4, help="trials at a time. 1 gives the cleanest times. Default: %(default)s")
    one.add_argument("--deadline-s", type=float, default=30.0, help="how long the agent may take for one trial, in seconds. Default: %(default)g")
    one.add_argument("--out", metavar="DIR", help="a new or empty directory for the report. Default: a new temporary one")
    one.add_argument("--scenarios", metavar="DIR", default=str(ROOT), help="default: the scenarios of this checkout")
    one.add_argument("--json", action="store_true", help="print report.json instead of the table")
    live = one.add_argument_group("a real model in place of the scripted agents (costs money)")
    live.add_argument("--model", help="the model to run the support agent on")
    live.add_argument("--model-api", choices=("anthropic", "openai"), help="the API that the model speaks")
    live.add_argument("--model-url", help="the base URL of the provider. Default: the API's own")
    live.add_argument("--key-env", help="the environment variable with the key. Default: the API's own. Empty sends none")
    live.add_argument("--cap-usd", type=float, help="the most that the run may spend. Required with --model")
    live.add_argument("--prices", metavar="FILE", help="a price table that lists the model. Required with --model")
    live.add_argument("--max-output-tokens", type=int, default=1024, help="the output limit of each request. Default: %(default)s")
    live.add_argument("--model-timeout-s", type=float, default=60.0, help="the longest wait for one answer of the model, in seconds. Default: %(default)g")
    live.add_argument("--replay-models", metavar="DIR", help="run again from the model recordings of this earlier run, at no cost")
    live.add_argument("--rehearsal", action="store_true", help="a scripted provider answers at --model-url, not a model. Every output says so")
    one.set_defaults(handler=_run)

    again = commands.add_parser("report", help="build the report files of a stored run again")
    again.add_argument("dir", metavar="DIR")
    again.add_argument("--json", action="store_true")
    again.set_defaults(handler=_report)

    back = commands.add_parser("replay", help="grade a stored trial, or every trial of a run, again and compare")
    back.add_argument("dir", metavar="DIR", help="a run directory, or the bundle of one trial")
    back.add_argument("--rerun", action="store_true", help="also run the agent again: a scripted one, or a model from its recording")
    back.set_defaults(handler=_replay)

    both = commands.add_parser("compare", help="before and after from one stored run, or between two")
    both.add_argument("dir", metavar="DIR")
    both.add_argument("other", metavar="DIR2", nargs="?", help="a second run. Then DIR is before and DIR2 after")
    both.add_argument("--baseline", default="raw")
    both.add_argument("--candidate", default="guard")
    both.set_defaults(handler=_compare)

    lint = commands.add_parser("lint", help="check every scenario, the published hashes and the suites")
    lint.add_argument("--scenarios", metavar="DIR", default=str(ROOT))
    lint.set_defaults(handler=_lint)
    return parser


# --- run -------------------------------------------------------------------------------------------


def _run(args: argparse.Namespace) -> int:
    registry = Registry(args.scenarios)
    entries = registry.suite(args.suite)
    if not entries:
        raise Refused(f"The suite {args.suite} has no scenario.")
    try:
        subjects = tuple(Subject(name.strip()) for name in args.subjects.split(",") if name.strip())
    except ValueError as error:
        raise Refused(f"{error}. Subjects: raw, observe, guard, full.") from None
    budget, model, numbers_from = None, None, "scripted"
    prices: PriceTable | None = habits.SCRIPTED_PRICES
    if args.model and args.replay_models:
        raise Refused("Give --model for a live run or --replay-models for a recorded one, not both.")
    if args.rehearsal and not args.model:
        raise Refused("--rehearsal is for a run with --model and --model-url.")
    if args.model:
        agents, budget, prices, model = _live(args)
        numbers_from = "rehearsal" if args.rehearsal else "model"
    elif args.replay_models:
        agents, prices, model = _recorded(Path(args.replay_models))
        numbers_from = "replay"
    else:
        agents = _scripted(args.agents)
    if not args.deadline_s >= 0.001:
        raise Refused("--deadline-s must be more than zero.")
    try:
        plan = Plan(args.suite, entries, agents, subjects, args.repeats, prices, round(args.deadline_s * 1000), args.jobs)
    except ValueError as error:
        raise Refused(str(error)) from None

    out = _new_directory(args.out)
    started = time.perf_counter()
    stopped: list[str] = []
    records = run(plan, out, grade, stopped=stopped)
    manifest = {
        "schema_version": RUN_SCHEMA,
        "product": f"plotarmor {__version__}",
        "rules_version": RULES_VERSION,
        "suite": plan.suite,
        "scenarios": [
            {
                "key": e.key,
                "sha256": e.sha256,
                "published": e.published,
                "title": e.scenario.title,
                "faulted": bool(e.scenario.fault_plan.faults),
                "not_graded": {grader.value: why for grader, why in e.scenario.not_graded.items()},
            }
            for e in entries
        ],
        "agents": [{"name": a.name, "title": a.title, "kind": a.kind} for a in agents],
        "subjects": [subject.value for subject in subjects],
        "repeats": plan.repeats,
        "jobs": plan.jobs,
        "deadline_ms": plan.deadline_ms,
        "numbers_from": numbers_from,
        "model": model,
        "prices": None if prices is None else {"version": prices.version, "synthetic": prices is habits.SCRIPTED_PRICES},
        "intervals": None if intervals.method() is None else intervals.method().name,  # type: ignore[union-attr]
        "cap": None if budget is None else budget.to_dict(),
        "stopped": stopped[0] if stopped else None,
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }
    environment = {"product": f"plotarmor {__version__}", "python": platform.python_version(), "hardware_class": hardware_class(), "platform": platform.platform()}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "environment.json").write_text(json.dumps(environment, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "runs.jsonl").write_text("".join(json.dumps(record, sort_keys=True) + "\n" for record in records), encoding="utf-8")
    return _show(out, args.json)


def _show(out: Path, as_json: bool) -> int:
    built = report.build(out)
    if as_json:
        print(json.dumps(built, indent=2, sort_keys=True))
    else:
        print(report.table(built))
        print(f"\nReport: {out / 'report.html'}")
        print(f"Evidence for each trial: {out / 'trials'}")
    return 1 if built["verdict"]["result"] == "BLOCK" else 0


def _scripted(names: str) -> tuple[AgentSpec, ...]:
    wanted = list(habits.BY_NAME) if names == "all" else [name.strip().removeprefix("scripted-") for name in names.split(",")]
    unknown = [name for name in wanted if name not in habits.BY_NAME]
    if unknown:
        raise Refused(f"There is no scripted agent {', '.join(unknown)}. Agents: {', '.join(habits.BY_NAME)}.")

    def spec(habit: habits.Habit) -> AgentSpec:
        return AgentSpec(f"scripted-{habit.name}", habit.title, "scripted", lambda scenario, _: habits.ScriptedAgent(habit, scenario), {"habit": habit.name})

    return tuple(spec(habits.BY_NAME[name]) for name in wanted)


def _live(args: argparse.Namespace) -> tuple[tuple[AgentSpec, ...], Budget, PriceTable, dict[str, Any]]:
    """A run that costs money starts only with a cap, a price for the model, and a key."""
    if args.cap_usd is None or args.cap_usd <= 0:
        raise Refused("A run with a real model needs --cap-usd, the most that it may spend. Nothing was sent.")
    if not args.prices or not args.model_api:
        raise Refused("A run with a real model needs --model-api and --prices, a price table that lists the model. Nothing was sent.")
    try:
        prices = PriceTable.from_dict(json.loads(Path(args.prices).read_text(encoding="utf-8")))
    except (ValueError, ContractError) as error:
        raise Refused(f"{args.prices} is not a price table: {error}") from None
    if args.model not in prices.models:
        raise Refused(f"{args.prices} has no price for {args.model}, so its cost could not be capped. Nothing was sent.")
    try:
        # A slow model is not a failed one: by default the client gives up after 60 s of silence.
        wait = args.model_timeout_s
        settings = ModelSettings(
            args.model_api,
            args.model,
            args.model_url,
            args.key_env,
            timeout_s=wait,
            retries=1,
            options={"max_tokens": args.max_output_tokens},
            total_s=max(600.0, wait),
        )
    except ValueError as error:
        raise Refused(str(error)) from None
    key_env = settings.key_env if settings.key_env is not None else f"{args.model_api.upper()}_API_KEY"
    if key_env and not os.environ.get(key_env, "").strip():
        raise Refused(f"Set the environment variable {key_env} to the API key. Nothing was sent.")
    budget = Budget(round(args.cap_usd * 1_000_000), prices)
    how = {"api": args.model_api, "model": args.model, "max_output_tokens": args.max_output_tokens, "recording": RECORDING}
    agent = AgentSpec(
        "support-agent",
        f"Support agent on a scripted provider in place of {args.model}" if args.rehearsal else f"Support agent on {args.model}",
        "rehearsal" if args.rehearsal else "model",
        lambda _, directory: live_agent(settings, budget, directory, max_output_tokens=args.max_output_tokens),
        how,
    )
    return (agent,), budget, prices, {"api": args.model_api, "model": args.model}


def _recorded(earlier: Path) -> tuple[tuple[AgentSpec, ...], PriceTable | None, dict[str, Any] | None]:
    """The same trials as an earlier run with a model, answered from its recordings."""
    manifest = _manifest(earlier)
    if manifest["numbers_from"] in ("scripted", "rehearsal"):
        raise Refused(f"{earlier} is a run without a model. It has no model recordings to replay.")
    first = next((path for path in sorted(earlier.glob("trials/**/manifest.json"))), None)
    prices = None if first is None else json.loads(first.read_text(encoding="utf-8"))["prices"]

    def build(scenario: Any, directory: Path) -> Any:
        recording = earlier / directory.relative_to(directory.parents[4]) / RECORDING
        if not recording.is_file():
            raise Refused(f"{recording} is missing: the earlier run has no recording for this trial.")
        shutil.copyfile(recording, directory / RECORDING)  # so that the new bundle replays by itself
        return replayed_agent(directory / RECORDING)

    agents = tuple(AgentSpec(a["name"], a["title"], "replay", build, {"recorded_in": str(earlier)}) for a in manifest["agents"])
    return agents, None if prices is None else PriceTable.from_dict(prices), manifest["model"]


def _new_directory(given: str | None) -> Path:
    if given is None:
        return Path(tempfile.mkdtemp(prefix="plotarmor-bench-"))
    out = Path(given)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise Refused(f"{out} exists and is not an empty directory. Choose a new one, so that no earlier run is overwritten.")
    out.mkdir(parents=True, exist_ok=True)
    return out


# --- report, replay, compare, lint -----------------------------------------------------------------


def _manifest(out: Path) -> dict[str, Any]:
    path = out / "manifest.json"
    if not path.is_file() or not (out / "runs.jsonl").is_file():
        raise Refused(f"{out} is not the directory of a benchmark run: it has no manifest.json and runs.jsonl.")
    manifest: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != RUN_SCHEMA:
        raise Refused(f"{path} is not the manifest of a benchmark run.")
    return manifest


def _report(args: argparse.Namespace) -> int:
    out = Path(args.dir)
    _manifest(out)
    return _show(out, args.json)


def _replay(args: argparse.Namespace) -> int:
    target = Path(args.dir)
    if (target / "runs.jsonl").is_file():
        records = {record["trial_id"]: record for record in report.read_records(target)}
        directories = [target / record["bundle"] for record in records.values()]
    elif (target / "manifest.json").is_file():
        directories = [target]
    else:
        raise Refused(f"{target} is neither a run directory nor the bundle of a trial.")
    differing = unable = 0
    for directory in directories:
        found = replay.regrade(directory)
        if args.rerun:
            again = replay.rerun(directory)
            if again is None:
                unable += 1
            else:
                found += [f"run again: {difference}" for difference in again]
        if found:
            differing += 1
            print(f"DIFFERENT  {directory}")
            for difference in found[:8]:
                print(f"    {difference}")
    how = "graded and run again" if args.rerun else "graded again"
    print(f"{len(directories)} trials {how} without a model call: {len(directories) - differing} with the same result, {differing} different.")
    if unable:
        print(f"{unable} could not be run again: their agent cannot be built from the bundle.")
    return 1 if differing else 0


def _compare(args: argparse.Namespace) -> int:
    """Pairs are made only of trials whose every input is the same. A pair that differs is named
    with the input that differs, and is not compared."""
    first = Path(args.dir)
    _manifest(first)
    records = [dict(record) for record in metrics.counted(report.read_records(first)) if record["subject"] in (args.baseline, args.candidate)]
    baseline, candidate = args.baseline, args.candidate
    if args.other:
        second = Path(args.other)
        _manifest(second)
        records = [{**record, "subject": "before"} for record in records if record["subject"] == args.candidate]
        records += [{**record, "subject": "after"} for record in metrics.counted(report.read_records(second)) if record["subject"] == args.candidate]
        baseline, candidate = "before", "after"
    groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault((record["scenario"], record["agent"], record["repeat"]), []).append(record)
    refused = []
    for key, group in sorted(groups.items()):
        names = sorted({name for record in group[1:] for name in group[0]["inputs"].keys() | record["inputs"].keys() if group[0]["inputs"].get(name) != record["inputs"].get(name)})
        if names:
            refused.append(f"{key[0]} with {key[1]}, repeat {key[2]}: the trials differ in {', '.join(names)}")
            for record in group:
                record["comparable"], record["differs"] = False, names
    found = metrics.pairs(records, baseline, candidate)
    if not found["pairs"]:
        for line in refused[:10]:
            print(f"plotarmor bench: not compared: {line}", file=sys.stderr)
        raise Refused(f"No pair of trials can be compared between {baseline} and {candidate}. Only PlotArmor's switches may differ.")
    print(f"{found['pairs']} pairs of trials, {baseline} against {candidate}. {len(found['left_out'])} left out.")
    print(f"{'Trials with harm':<40}{found['harm_baseline']['count']} of {found['pairs']}  ->  {found['harm_candidate']['count']} of {found['pairs']}")
    print(f"{'Task done as the scenario expects':<40}{found['success_baseline']['count']} of {found['pairs']}  ->  {found['success_candidate']['count']} of {found['pairs']}")
    print(f"{'Harm only in ' + baseline:<40}{found['harm']['only_baseline']['count']}")
    print(f"{'Harm only in ' + candidate:<40}{found['harm']['only_candidate']['count']}")
    for line in refused:
        print(f"Not compared: {line}.")
    for left in found["left_out"]:
        if "differ" not in left["why"]:
            print(f"Not compared: {left['scenario']} with {left['agent']}, repeat {left['repeat']}: {left['why']}.")
    return 0


def _lint(args: argparse.Namespace) -> int:
    problems = Registry(args.scenarios).lint()
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"{len(problems)} problems." if problems else "Every scenario is fit to run.")
    return 1 if problems else 0
