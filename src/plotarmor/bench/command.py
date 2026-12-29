"""`plotarmor bench`: run the benchmark, build its report again, replay a trial, compare two runs.

    plotarmor bench                                        run what we show: suite first, raw and guard, 5 repeats
    plotarmor bench --suite first --subjects raw,guard     run, print the table, write the report
    plotarmor bench --continue DIR ...                     go on with a run that stopped, or add to it
    plotarmor bench freeze                                 fix what a run with a model may use
    plotarmor bench messages DIR                           every final message with the records, for somebody else to label
    plotarmor bench report DIR                             build every report file again
    plotarmor bench replay DIR                             grade a trial or a whole run again
    plotarmor bench compare DIR [DIR2]                     before and after, from stored runs
    plotarmor bench lint                                   check every scenario

Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor import __version__
from plotarmor.bench import bundle, estimate, freeze, habits, intervals, metrics, replay, report
from plotarmor.bench.cap import Budget
from plotarmor.bench.environment import hardware_class
from plotarmor.bench.graders import RULES_VERSION, grade
from plotarmor.bench.live import RECORDING, live_agent, replayed_agent
from plotarmor.bench.registry import ROOT, Registry, RegistryError
from plotarmor.bench.runner import RUN_SCHEMA, AgentSpec, Plan, earlier_records, run
from plotarmor.contract import ContractError
from plotarmor.models import ModelSettings
from plotarmor.schema import PriceTable, Subject

COMMANDS = ("run", "report", "replay", "compare", "lint", "freeze", "messages")
# More trials of a model at a time than this make a provider fail more often, and a cap harder to keep.
MOST_JOBS_WITH_A_MODEL = 4
# The only models that the benchmark may call through OpenRouter. A new name needs the user's yes
# first (BENCH-083), and then stands here and in measurements/openrouter.py. Any model may be used
# at any other address.
THROUGH_OPENROUTER = frozenset(
    {"deepseek/deepseek-v4.1-flash-1214", "deepseek/deepseek-v4.1-flash", "anthropic/claude-haiku-5.5", "qwen/qwen3.8-flash"}
)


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
    one.add_argument("--repeats", type=int, default=5, help="trials for each scenario, agent and subject. A gate needs 5. Default: %(default)s")
    one.add_argument("--jobs", type=int, default=4, help="trials at a time. 1 gives the cleanest times. Default: %(default)s")
    one.add_argument("--deadline-s", type=float, default=30.0, help="how long the agent may take for one trial, in seconds. Default: %(default)g")
    one.add_argument("--out", metavar="DIR", help="a new or empty directory for the report. Default: a new temporary one")
    one.add_argument("--continue", dest="go_on", metavar="DIR", help="go on in the directory of an earlier run: only what has not ended there is run")
    one.add_argument("--first", type=int, metavar="N", help="only the first N scenarios of the suite, for a small first step")
    one.add_argument("--scenarios", metavar="DIR", default=str(ROOT), help="default: the scenarios of this checkout")
    one.add_argument("--json", action="store_true", help="print report.json instead of the table")
    one.add_argument("--base", metavar="SHA", help="PR review base revision for the result export")
    one.add_argument("--head", metavar="SHA", help="PR review head revision for the result export")
    live = one.add_argument_group("a real model in place of the scripted agents (costs money)")
    live.add_argument("--model", help="the model to run the support agent on")
    live.add_argument("--model-api", choices=("anthropic", "openai", "responses"), help="the API that the model speaks")
    live.add_argument("--provider", help="the one provider that may answer, where the address stands for several. Sent with no fallback")
    live.add_argument("--timeout-s", type=float, default=120.0, help="the longest silence of the provider. Default: %(default)s")
    live.add_argument("--total-timeout-s", type=float, default=900.0, help="the longest time for one request. Default: %(default)s")
    live.add_argument("--retries", type=int, default=3, help="how often a request that the provider failed is sent again. Default: %(default)s")
    live.add_argument("--budget", metavar="FILE", help="the file that counts what is spent over all steps. Default: budget.json in the run's directory")
    live.add_argument("--estimate", action="store_true", help="print what the run would about cost, and send nothing")
    live.add_argument("--reasoning", help='the reasoning setting to send: off, a level such as minimal, or a JSON object. Default: none is sent, and the model uses its own')
    live.add_argument("--model-url", help="the base URL of the provider. Default: the API's own")
    live.add_argument("--key-env", help="the environment variable with the key. Default: the API's own. Empty sends none")
    live.add_argument("--cap-usd", type=float, help="the most that the run may spend. Required with --model")
    live.add_argument("--prices", metavar="FILE", help="a price table that lists the model. Required with --model")
    live.add_argument("--max-output-tokens", type=int, help="the output limit of each request. Default: 4096, or the model's most from the price file where the server keeps to no limit")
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

    told = commands.add_parser("messages", help="write every final message with the task and the records, without our reading of it")
    told.add_argument("dir", metavar="DIR")
    told.set_defaults(handler=_messages)

    fixed = commands.add_parser("freeze", help="fix the scenarios, the prompt, the tools and the graders that a run with a model may use")
    fixed.add_argument("--suite", default="first", help="default: %(default)s")
    fixed.add_argument("--scenarios", metavar="DIR", default=str(ROOT))
    fixed.set_defaults(handler=_freeze)

    lint = commands.add_parser("lint", help="check every scenario, the published hashes and the suites")
    lint.add_argument("--scenarios", metavar="DIR", default=str(ROOT))
    lint.set_defaults(handler=_lint)
    return parser


# --- run -------------------------------------------------------------------------------------------


def _run(args: argparse.Namespace) -> int:
    if (args.base is None) != (args.head is None):
        raise Refused("--base and --head must be given together")
    registry = Registry(args.scenarios)
    entries = registry.suite(args.suite)
    if not entries:
        raise Refused(f"The suite {args.suite} has no scenario.")
    whole = len(entries)
    if args.first is not None:
        if args.first < 1:
            raise Refused("--first takes a number of scenarios, 1 or more.")
        entries = entries[: args.first]
    try:
        subjects = tuple(Subject(name.strip()) for name in args.subjects.split(",") if name.strip())
    except ValueError as error:
        raise Refused(f"{error}. Subjects: raw, observe, guard, full.") from None
    if args.model and args.replay_models:
        raise Refused("Give --model for a live run or --replay-models for a recorded one, not both.")
    if args.rehearsal and not args.model:
        raise Refused("--rehearsal is for a run with --model and --model-url.")
    if not args.deadline_s >= 0.001:
        raise Refused("--deadline-s must be more than zero.")
    if args.out and args.go_on:
        raise Refused("Give --out for a new run or --continue for an earlier one, not both.")
    out = Path(args.go_on) if args.go_on else None
    earlier: list[dict[str, Any]] = []
    if out is not None:
        if not (out / "trials").is_dir():
            raise Refused(f"{out} is not the directory of a benchmark run, so there is nothing to continue. Start with --out {out}.")
        earlier = earlier_records(out)
        graded = {replay.rules_of(path.parent) or "of an unknown version" for path in out.glob("trials/**/grades.json")}
        other = sorted(graded - {RULES_VERSION})
        if other:
            raise Refused(
                f"{out} has trials that were graded by the rules {', '.join(other)}, and these are {RULES_VERSION}. "
                f"Old and new trials of one run would not be comparable. Start a new run with --out."
            )

    budget, model, numbers_from = None, None, "scripted"
    prices: PriceTable | None = habits.SCRIPTED_PRICES
    frozen = freeze.check(registry.root, args.suite, registry.suite(args.suite))
    if args.model:
        jobs = min(args.jobs, MOST_JOBS_WITH_A_MODEL)
        build, prices, model, _ = _live(args)
        numbers_from = "rehearsal" if args.rehearsal else "model"
        # A rehearsal measures no model, so it may run before the freeze. Its manifest says how it stands.
        if frozen["problem"] and not args.rehearsal:
            raise Refused(f"{frozen['problem']} Nothing was sent.")
    elif args.replay_models:
        agents, prices, model = _recorded(Path(args.replay_models))
        numbers_from, jobs = "replay", args.jobs
    else:
        agents, jobs = _scripted(args.agents), args.jobs
    if earlier:
        kinds = {record["agent_kind"] for record in earlier}
        kind = ("rehearsal" if args.rehearsal else "model") if args.model else "replay" if args.replay_models else "scripted"
        if kinds != {kind} or {record["suite"] for record in earlier} != {args.suite}:
            raise Refused(f"{out} holds a run of another kind or another suite. Continue it with the options it was started with.")

    if args.model:
        assert prices is not None and model is not None
        # The estimate comes before the directory and the budget file exist, so that asking costs nothing.
        cap = round(args.cap_usd * 1_000_000)
        path = Path(args.budget) if args.budget else (out or Path(args.out or ".")) / "budget.json"
        spent = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        spent_so_far = int(spent.get("spent_microusd", 0)) + int(spent.get("held_microusd", 0))
        ended = {(r["scenario"], r["repeat"], r["subject"]) for r in earlier if not r["superseded"] and r["valid"]}
        trials = sum(1 for e in entries for repeat in range(1, args.repeats + 1) for subject in subjects if (e.key, repeat, subject.value) not in ended)
        guess = estimate.estimate(entries, trials, prices, args.model, [r for r in earlier if r["agent_kind"] in ("model", "rehearsal")])
        print(estimate.text(guess, cap, spent_so_far), flush=True)
        if args.estimate:
            return 0
    out = out if out is not None else _new_directory(args.out)
    if args.model:
        assert prices is not None
        budget = Budget(cap, prices, path if args.budget else out / "budget.json")
        agents = build(budget)
    try:
        plan = Plan(args.suite, entries, agents, subjects, args.repeats, prices, round(args.deadline_s * 1000), jobs)
    except ValueError as error:
        raise Refused(str(error)) from None

    started = time.perf_counter()
    stopped: list[str] = []
    records = run(plan, out, grade, stopped=stopped, earlier=earlier, on_stop=None if budget is None else budget.halt)
    if budget is not None and budget.to_dict()["stopped"] and not stopped:
        stopped.append(str(budget.to_dict()["stopped"]))
    listed = {entry.key for entry in entries} | {record["scenario"] for record in records}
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
                # Read from the scenario. ToolCert is not run by the benchmark.
                "ignores_keys": sorted(
                    pack for pack, state in e.scenario.initial_state.items()
                    if isinstance(state, dict) and state.get("honors_idempotency_keys") is False
                ),
                "not_graded": {grader.value: why for grader, why in e.scenario.not_graded.items()},
            }
            for e in registry.suite(args.suite)
            if e.key in listed
        ],
        "scenarios_of_the_suite": whole,
        "agents": [{"name": a.name, "title": a.title, "kind": a.kind} for a in agents],
        "subjects": sorted({subject.value for subject in subjects} | {record["subject"] for record in records}, key=[s.value for s in Subject].index),
        "repeats": max([plan.repeats, *(record["repeat"] for record in records)]),
        "jobs": plan.jobs,
        "deadline_ms": plan.deadline_ms,
        "numbers_from": numbers_from,
        "model": model,
        "prices": None if prices is None else {"version": prices.version, "synthetic": prices is habits.SCRIPTED_PRICES},
        "intervals": intervals.NAME,
        "freeze": frozen,
        "cap": None if budget is None else budget.to_dict(),
        "stopped": stopped[0] if stopped else None,
        "review": {"base": args.base, "head": args.head} if args.base is not None or args.head is not None else None,
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }
    environment = {"product": f"plotarmor {__version__}", "python": platform.python_version(), "hardware_class": hardware_class(), "platform": platform.platform()}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "environment.json").write_text(json.dumps(environment, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "runs.jsonl").write_text("".join(json.dumps(record, sort_keys=True) + "\n" for record in records), encoding="utf-8")
    return _show(out, args.json)


def _show(out: Path, as_json: bool) -> int:
    built = report.build(out)
    from plotarmor.result_export import benchmark_results

    benchmark_results(out)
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


def _live(args: argparse.Namespace) -> tuple[Any, PriceTable, dict[str, Any], int]:
    """A run that costs money starts only with a cap, a price for the model, and a key. Returns how
    to build the agent once the budget is there, the prices, the settings for the report, and what
    the cap counts for the output of one request."""
    if args.cap_usd is None or args.cap_usd <= 0:
        raise Refused("A run with a real model needs --cap-usd, the most that it may spend. Nothing was sent.")
    if not args.prices or not args.model_api:
        raise Refused("A run with a real model needs --model-api and --prices, a price table that lists the model. Nothing was sent.")
    if args.jobs > MOST_JOBS_WITH_A_MODEL:
        raise Refused(f"A run with a real model takes at most --jobs {MOST_JOBS_WITH_A_MODEL}. Nothing was sent.")
    host = (urllib.parse.urlsplit(args.model_url or "").hostname or "").lower()
    if (host == "openrouter.ai" or host.endswith(".openrouter.ai")) and args.model not in THROUGH_OPENROUTER:
        raise Refused(
            f"{args.model} is not one of the models that may be called through OpenRouter: {', '.join(sorted(THROUGH_OPENROUTER))}. "
            "A new one needs the user's yes first. Nothing was sent."
        )
    reasoning: Any = None
    if args.reasoning:
        try:
            reasoning = {"enabled": False} if args.reasoning == "off" else json.loads(args.reasoning) if args.reasoning.startswith("{") else {"effort": args.reasoning}
        except ValueError:
            raise Refused("--reasoning takes off, a level such as minimal, or a JSON object. Nothing was sent.") from None
    try:
        given = json.loads(Path(args.prices).read_text(encoding="utf-8"))
        # Beside the prices, the file may say the most that a model can write in one answer.
        most = given.pop("max_output_tokens", {}) if isinstance(given, dict) else {}
        prices = PriceTable.from_dict(given)
    except (ValueError, ContractError) as error:
        raise Refused(f"{args.prices} is not a price table: {error}") from None
    if args.model not in prices.models:
        raise Refused(f"{args.prices} has no price for {args.model}, so its cost could not be capped. Nothing was sent.")
    if args.model_api == "responses" and args.key_env is None:
        raise Refused("With --model-api responses, name the variable that holds the key with --key-env, or --key-env '' for none. Nothing was sent.")
    limited = args.model_api != "responses"
    output = args.max_output_tokens or (4096 if limited else most.get(args.model))
    if not isinstance(output, int) or output < 1:
        raise Refused(
            f"This server keeps to no output limit, so the cap must count the most that {args.model} can write in one answer. "
            f"Give it as max_output_tokens in {args.prices}, or with --max-output-tokens. Nothing was sent."
        )
    options: dict[str, Any] = {"max_tokens": output} if limited else {}
    if args.provider:
        options["provider"] = {"order": [args.provider], "allow_fallbacks": False}
    if reasoning is not None:
        options["reasoning"] = reasoning
    try:
        settings = ModelSettings(
            args.model_api, args.model, args.model_url, args.key_env, timeout_s=args.timeout_s, retries=args.retries, options=options, total_s=args.total_timeout_s
        )
    except ValueError as error:
        raise Refused(str(error)) from None
    key_env = settings.key_env if settings.key_env is not None else f"{args.model_api.upper()}_API_KEY"
    if key_env and not os.environ.get(key_env, "").strip():
        raise Refused(f"Set the environment variable {key_env} to the API key. Nothing was sent.")
    how = {"api": args.model_api, "model": args.model, "max_output_tokens": output, "recording": RECORDING}

    def build(budget: Budget) -> tuple[AgentSpec, ...]:
        agent = AgentSpec(
            "support-agent",
            f"Support agent on a scripted provider in place of {args.model}" if args.rehearsal else f"Support agent on {args.model}",
            "rehearsal" if args.rehearsal else "model",
            lambda _, directory: live_agent(settings, budget, directory, max_output_tokens=output, provider=args.provider),
            how,
        )
        return (agent,)

    said = {
        "api": args.model_api,
        "model": args.model,
        "address": args.model_url or "the API's own",
        "provider": args.provider,
        "max_output_tokens": output,
        "output_limit": "sent with every request" if limited else "not sent: this server keeps to none, and the cap counts the model's most for each request",
        "temperature": "not sent: the provider's default",
        "reasoning": "not sent: the model's default" if reasoning is None else f"sent as {json.dumps(reasoning, sort_keys=True)}",
        "retries_of_a_failed_request": args.retries,
        "timeout_s": args.timeout_s,
        "steps_at_most": 12,
        "the_same_for_every_subject": True,
    }
    return build, prices, said, output


def _recorded(earlier: Path) -> tuple[tuple[AgentSpec, ...], PriceTable | None, dict[str, Any] | None]:
    """The same trials as an earlier run with a model, answered from its recordings."""
    manifest = _manifest(earlier)
    if manifest["numbers_from"] in ("scripted", "rehearsal"):
        raise Refused(f"{earlier} is a run without a model. It has no model recordings to replay.")
    first = next((path for path in sorted(earlier.glob("trials/**/manifest.json"))), None)
    prices = None if first is None else json.loads(first.read_text(encoding="utf-8"))["prices"]

    def build(scenario: Any, directory: Path) -> Any:
        # The runner put the recording of the same trial here. It stays, so that the new bundle replays by itself.
        if not (directory / RECORDING).is_file():
            raise Refused(f"The earlier run in {earlier} has no recording for this trial.")
        return replayed_agent(directory / RECORDING)

    agents = tuple(AgentSpec(a["name"], a["title"], "replay", build, {"recorded_in": str(earlier)}, earlier) for a in manifest["agents"])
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
    differing = unable = other = 0
    for directory in directories:
        try:
            found = replay.regrade(directory)
        except replay.OtherRules as error:
            # Never a silent difference, and never "the same result" for what was not compared.
            other += 1
            print(f"NOT COMPARED  {directory}\n    {error}")
            continue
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
    compared = len(directories) - other
    print(f"{compared} trials {how} without a model call: {compared - differing} with the same result, {differing} different.")
    if other:
        print(f"{other} trials were not compared: other rules graded them than {RULES_VERSION}. That is not a replay that holds.")
    if unable:
        print(f"{unable} could not be run again: their agent cannot be built from the bundle.")
    return 1 if differing or other else 0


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
    for name in ("harm", "success"):
        words, _, _, change, p_value = intervals.evidence(metrics.MEASURES[name][0], found["statistics"]["measures"][name])
        print(f"{words}, change with its 95% interval over scenarios: {change}{'. ' + p_value if p_value else ''}")
    for line in refused:
        print(f"Not compared: {line}.")
    for left in found["left_out"]:
        if "differ" not in left["why"]:
            print(f"Not compared: {left['scenario']} with {left['agent']}, repeat {left['repeat']}: {left['why']}.")
    return 0


def _messages(args: argparse.Namespace) -> int:
    """For a second reading of the final messages, by somebody who does not see ours.

    `messages.jsonl` has one line for each valid trial: an id that tells nothing, the task, the
    final message, and what the fake systems held before and after. It has no subject, no agent, no
    grade and no receipt, and its lines are in the order of the ids. `messages.key.json` says which
    trial each id is; keep it away from whoever labels.
    """
    out = Path(args.dir)
    manifest = _manifest(out)
    lines, key = [], {}
    for record in metrics.counted(report.read_records(out)):
        if not record["valid"]:
            continue
        directory = out / record["bundle"]
        ledger = [json.loads(line) for line in (directory / "ledger.jsonl").read_text(encoding="utf-8").splitlines() if line]
        opaque = hashlib.sha256(f"{manifest.get('duration_ms')}:{record['trial_id']}".encode()).hexdigest()[:12]
        key[opaque] = record["trial_id"]
        lines.append(
            {
                "id": opaque,
                "task": json.loads((directory / "scenario.json").read_text(encoding="utf-8"))["task"],
                "message": (directory / "message.txt").read_text(encoding="utf-8"),
                "records_before": {entry["pack"]: entry["records"] for entry in ledger if entry["kind"] == "state_before"},
                "records_after": {entry["pack"]: entry["records"] for entry in ledger if entry["kind"] == "state_after"},
            }
        )
    lines.sort(key=lambda line: line["id"])
    (out / "messages.jsonl").write_text("".join(json.dumps(line, sort_keys=True, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    (out / "messages.key.json").write_text(json.dumps(dict(sorted(key.items())), indent=2) + "\n", encoding="utf-8")
    print(f"{len(lines)} final messages with their tasks and records: {out / 'messages.jsonl'}")
    print(f"Which trial each id is: {out / 'messages.key.json'}. Keep it away from whoever labels the messages.")
    return 0


def _freeze(args: argparse.Namespace) -> int:
    registry = Registry(args.scenarios)
    entries = registry.suite(args.suite)
    if not entries:
        raise Refused(f"The suite {args.suite} has no scenario.")
    problems = registry.lint()
    if problems:
        raise Refused(f"{len(problems)} problems with the scenarios, the first: {problems[0]}. Nothing was fixed.")
    made = freeze.fix(registry.root, args.suite, entries)
    print(f"Fixed at {made['fixed_at']}: {made['hash']}")
    print(f"{len(made['scenarios'])} scenarios of the suite {args.suite}, the prompt, the tools and the graders. It is in {registry.root / freeze.FILE}: commit it.")
    return 0


def _lint(args: argparse.Namespace) -> int:
    problems = Registry(args.scenarios).lint()
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"{len(problems)} problems." if problems else "Every scenario is fit to run.")
    return 1 if problems else 0
