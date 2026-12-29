"""Run PlotArmor's own benchmark on a real model, on all four subjects, under a spending ledger.

    python -m measurements.full_product rehearse --model deepseek-1214 --out FOLDER
    OPENROUTER_API_KEY=... python -m measurements.full_product run --model deepseek-1214 --commit PIN \\
        --ledger FILE --out FOLDER
    OPENROUTER_API_KEY=... python -m measurements.full_product run --model haiku --commit PIN \\
        --ledger FILE --out FOLDER
    python -m measurements.full_product summary FOLDER [--first-repeats N]
    python -m measurements.full_product shield-alone

What runs is fixed in `plan.json` beside this file, and docs/full-product-benchmark-plan.md says why: the
suite, the subjects, and for each model its repeats, its cap, how many trials at a time and when it stops.
`run` takes nothing of that from the command line. It starts only in a clean worktree at the pinned commit
itself, which `--commit` names with all 40 characters, and `summary` counts a run with a model as a result
only where `plan.json` pins the commit that the run recorded. The pin is filled in by a later commit, in
which nothing else changes, as in docs/second-shield-runs.md.

The benchmark is `plotarmor bench`, started without any key. It reaches a model only through a relay of
this process, which asks the list of allowed models and the ledger before each request. `rehearse` is
the same run with a scripted provider in place of the model, at no cost: it shows that the whole way
works, and how many requests such a run sends. It proves nothing about a model.

Exit codes: 0 the run ended, 2 it could not start, 3 it was stopped and is not a result.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import inspect
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from threading import Lock
from typing import Any

import plotarmor
from measurements import openrouter
from measurements.acid_bench import relay
from measurements.full_product.upstream import ScriptedProvider
from measurements.responses_bridge import CapReached, Ledger, bind_run, budget_object
from plotarmor.bench import habits, metrics, report
from plotarmor.bench.environment import World
from plotarmor.bench.graders import grade
from plotarmor.bench.registry import ROOT as SCENARIOS
from plotarmor.bench.registry import Registry, RegistryError
from plotarmor.bench.trial import run_one
from plotarmor.schema import ModelPrice, PriceTable
from plotarmor.stats import Measurement, NotEnoughData, paired_difference

ROOT = Path(__file__).resolve().parents[2]
PLAN = Path(__file__).with_name("plan.json")
MODELS = Path(__file__).with_name("models.json")
WORD = "PLOTARMOR_BENCH_RELAY_WORD"  # the benchmark's key, which is worth nothing outside this run
MAX_STEPS = 12  # model requests in one trial at most, fixed in plotarmor.bench.live
MOST_PAUSE_S = 120.0
# One run at a time for each provider.
LOCKS = {"openrouter": "openrouter-{model}-{benchmark}.lock", "responses": "astra-gateway.lock"}
LOCK_ROOT = Path(tempfile.gettempdir()) / "plotarmor-full-product-locks"
HEALTH_TIMEOUT_S = 5.0
PROGRESS_S = 60.0  # between two lines that say how far the run is
END_S = 30.0  # for the benchmark to end by itself after a stop, before it is killed
NOT_ENDED = "This part of the run did not end: its command was killed. Go on with --continue."
MOST_AT_A_TIME = 4  # more trials of a model at a time make a provider fail more often, and each failure is charged
SUMMARY = "full-product.json"
# Said beside every count of false statements, in the summary itself.
GRADER_LIMIT = (
    "Limit of the grader of the final message: a false side remark can pass if its number stands by chance in "
    "another record of the run. What counts as a side effect comes from the ledger of the fake systems, not from the message. "
    "A message with a number or a name that the grader cannot place is not assessed, which is neither a failure nor a pass: "
    "7 of 71 honest messages were, when the rule was checked (BENCH-097)."
)
FULL = re.compile(r"[0-9a-f]{40}")


class Watch:
    """Counts what the relay sent, and ends the run when the provider keeps refusing.

    A request that fails stays in the ledger at all that it could have cost, so a provider that is down
    must not be asked again and again. After each failure nothing is sent for a while, and for twice as
    long after the next one in a row."""

    def __init__(self, send: relay.Send, in_a_row: int, in_all: int, pause_s: float = 0.0, failed_before: int = 0) -> None:
        self._send, self._in_a_row, self._in_all, self._pause_s = send, in_a_row, in_all, pause_s
        self._lock = Lock()
        self._row = 0
        self._not_before = 0.0
        self._failed_before = failed_before  # in earlier parts of the same run
        self.sent = self.failed = 0

    def __call__(self, body: dict[str, Any]) -> relay.Answer:
        while (wait := self._not_before - time.monotonic()) > 0:
            time.sleep(min(wait, 1.0))
        status, answer = self._send(body)
        with self._lock:
            self.sent += 1
            self._row = 0 if status == 200 else self._row + 1
            self.failed += status != 200
            if status != 200:
                self._not_before = time.monotonic() + min(self._pause_s * 2 ** (self._row - 1), MOST_PAUSE_S)
            failed = self._failed_before + self.failed
            if self._row >= self._in_a_row or failed >= self._in_all:
                why = f"{self._row} requests in a row" if self._row >= self._in_a_row else f"{failed} requests in all"
                raise CapReached(f"{why} failed at the provider, the last with HTTP {status}. Each one is charged in full.")
        return status, answer


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    names = [name for name in _models() if name != "about"]
    real = commands.add_parser("run", help="a run that costs money")
    real.add_argument("--model", required=True, choices=names)
    real.add_argument("--commit", required=True, metavar="PIN", help="the pinned commit, all 40 characters. The checkout must be at it")
    real.add_argument(
        "--plan", type=Path, default=PLAN,
        help="the plan.json of main, which pins this commit. Apart from the pin it must be the plan of this checkout",
    )
    real.add_argument("--ledger", type=Path, required=True, help="what was spent. Every run of this model on it shares the cap")
    real.add_argument("--out", type=Path, required=True, help="a new or empty folder")
    real.add_argument("--ext", type=Path, help=argparse.SUPPRESS)
    real.add_argument("--base-url", help="for a Responses route: the address of the gateway")
    real.add_argument("--continue", dest="go_on", action="store_true", help="go on in FOLDER with a run of the same commit that was stopped")
    dry = commands.add_parser("rehearse", help="the same run with a scripted provider, at no cost")
    dry.add_argument("--model", required=True, choices=names)
    dry.add_argument("--out", type=Path, required=True, help="a new or empty folder")
    dry.add_argument("--habit", default="retries-new-key", choices=list(habits.BY_NAME), help="default: %(default)s")
    dry.add_argument("--plan", type=Path, default=PLAN, help="another plan, to try something small")
    dry.add_argument("--scenarios", type=Path, default=SCENARIOS)
    dry.add_argument("--outage-after", type=int, metavar="N", help="the provider refuses every request after the first N")
    dry.add_argument("--continue", dest="go_on", action="store_true", help="go on in FOLDER with a rehearsal that was stopped")
    again = commands.add_parser("summary", help="count a finished run again from its files")
    again.add_argument("out", type=Path)
    again.add_argument("--first-repeats", type=int, metavar="N", help="count only the first N repeats, which must be complete: for a run that was stopped later")
    alone = commands.add_parser("shield-alone", help="scripted and unpaid: the Shield without ToolCert on the scenarios that are not admitted")
    alone.add_argument("--suite", default="first")
    alone.add_argument("--scenarios", type=Path, default=SCENARIOS)
    alone.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "shield-alone":
            view = shield_alone(args.suite, args.scenarios)
            print(json.dumps(view, indent=2, sort_keys=True) if args.json else _alone_text(view))
            return 0
        if args.command == "summary":
            found = summarize(args.out, args.first_repeats)
            print(_text(found))
            return 0 if found["rehearsal"] or found["pin"]["accepted"] else 2
        # A stop from outside, and a terminal that closes, end the benchmark too.
        before = {sign: signal.signal(sign, _interrupt) for sign in (signal.SIGTERM, signal.SIGHUP)}
        try:
            return start(args)
        finally:
            for sign, handler in before.items():
                signal.signal(sign, handler)
    except (Refused, RegistryError) as error:
        print(f"full-product: {error}", file=sys.stderr)
        return 2


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


@contextlib.contextmanager
def _alone(route: str, model: str, benchmark: str) -> Iterator[None]:
    """Hold the one machine-wide provider lock for the whole run."""
    LOCK_ROOT.mkdir(parents=True, exist_ok=True)
    lock = LOCK_ROOT / LOCKS[route].format(model=model, benchmark=benchmark)
    with lock.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(f"Another run holds {lock}. Wait for its end. Nothing was started.") from None
        yield


def _health_url(route: str, base_url: str | None) -> str:
    if route == "openrouter":
        return "https://openrouter.ai/api/v1/models"
    if not base_url:
        raise Refused("This model needs --base-url, the address of the gateway that speaks the Responses API.")
    return base_url.rstrip("/") + "/models"


def _provider_health(route: str, base_url: str | None, key: str) -> None:
    """Require a healthy provider endpoint before any run file or ledger is created."""
    request = urllib.request.Request(_health_url(route, base_url), headers={"Authorization": f"Bearer {key}"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=HEALTH_TIMEOUT_S) as response:
            if not 200 <= response.status < 300:
                raise Refused(f"The {route} provider health check returned HTTP {response.status}. Nothing was sent.")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as error:
        detail = f"HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else type(error).__name__
        raise Refused(f"The {route} provider health check failed ({detail}). Nothing was sent.") from None


@contextlib.contextmanager
def _folder(out: Path) -> Iterator[Any]:
    """Hold the folder of the run. The benchmark inherits the lock, so it is held as long as anything
    of this run still writes there, also after the command itself was killed."""
    with (out / "run.lock").open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(
                f"A part of this run still works in {out}: a benchmark whose command was killed goes on until it is through, "
                "and sends nothing. Wait for its end, and then go on with --continue. Nothing was started."
            ) from None
        yield file


def _counted(path: Path, before: int) -> dict[str, Any]:
    """What the ledger says about this run so far, from the line where its first part began."""
    lines = [budget_object(line) for line in path.read_text(encoding="utf-8").splitlines()[before:]]
    settled = [line for line in lines if line.get("kind") == "settle"]
    return {
        "requests": sum(line.get("kind") == "reserve" for line in lines),
        "requests_failed_and_charged_in_full": sum(not line["known"] for line in settled),
        "charged_usd": round(sum(line["usd"] for line in settled), 6),
    }


def _write(path: Path, value: Any) -> None:
    """Whole or not at all: a reader never finds half a file."""
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(part, path)


def _wait(process: subprocess.Popen[bytes], trials_folder: Path, trials: int) -> int:
    """The exit code of the benchmark. Until then, a line now and then says how far it is."""
    next_line = 0.0
    while True:
        if time.monotonic() >= next_line:
            ended = sum(1 for path in trials_folder.glob("*/*/*/*/manifest.json") if "-attempt" not in path.parent.name)
            print(f"{ended} of {trials} trials ended. NOT COMPLETE, and no result.", flush=True)
            next_line = time.monotonic() + PROGRESS_S
        try:
            return process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            continue


def _end(process: subprocess.Popen[bytes]) -> None:
    """Stop the benchmark and everything that it started, so that nothing goes on spending alone. It
    gets the time to write down what has ended, and is killed after that."""
    for sign, patience in ((signal.SIGINT, END_S), (signal.SIGKILL, None)):
        if process.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, sign)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(patience)


class Refused(Exception):
    """The run cannot start. Nothing was sent."""


def start(args: argparse.Namespace) -> int:
    rehearsal = args.command == "rehearse"
    plan = _plan(args.plan)
    spec, mine = _models()[args.model], plan["models"].get(args.model)
    if mine is None:
        raise Refused(f"The plan has no cap for {args.model}. Nothing was sent.")
    if mine["cap_usd"] > mine["limit_usd"]:
        raise Refused(
            f"The cap of ${mine['cap_usd']:,} for {args.model} is above the limit of ${mine['limit_usd']:,} that the user set "
            f"for this model over all runs on {mine['limit_set_on']}. Nothing was sent."
        )
    if (loaded := Path(plotarmor.__file__).resolve().parent) != ROOT / "src" / "plotarmor":
        # A worktree at the pin with the environment of another checkout would measure that other code.
        raise Refused(f"PlotArmor comes from {loaded}, not from this checkout. Set PYTHONPATH to {ROOT / 'src'}. Nothing was sent.")
    commit = _commit()
    if not rehearsal:
        if not FULL.fullmatch(args.commit):
            raise Refused("Give --commit with all 40 characters of the pinned commit. Nothing was sent.")
        pinned, tree = _pinned(plan, args.model)
        if pinned is None:
            raise Refused(
                "The plan does not pin a commit. A commit cannot name itself, so its own plan is open: "
                "give the plan.json of main with --plan. Nothing was sent."
            )
        if _without_the_pin(plan) != _without_the_pin(_plan(PLAN)):
            raise Refused(f"{args.plan} differs from the plan of this checkout in more than the pin. Nothing was sent.")
        if pinned != args.commit:
            raise Refused(f"The plan pins {pinned}, not {args.commit}. Nothing was sent.")
        if tree is None:
            raise Refused("The plan does not pin the Shield tree. Nothing was sent.")
        if tree != _shield_tree():
            raise Refused(
                f"The plan pins Shield tree {tree}, but this checkout has {_shield_tree()}. Nothing was sent."
            )
        if commit != args.commit:
            raise Refused(
                f"The pin is {args.commit}, and this checkout is {commit}. Start in a clean worktree at the pinned commit itself. Nothing was sent."
            )
    scenarios = args.scenarios if rehearsal else SCENARIOS
    entries = Registry(scenarios).suite(plan["suite"])
    if not entries:
        raise Refused(f"The suite {plan['suite']} has no scenario.")
    if bare := _without_a_text(entries):
        raise Refused(
            f"A model would see {len(bare)} tools with their name as their only description, such as {bare[0]}, "
            "and would have to guess what they do. Nothing was sent."
        )
    if spec["route"] == "openrouter":
        try:
            address, asked = relay.OPENROUTER, {"model": spec["model"], **spec["fixed"]}
            openrouter.check(address, asked, output_limit=spec["max_output"])
        except openrouter.NotAllowed as error:
            raise Refused(f"{error}. Nothing was sent.") from None
    if not rehearsal:
        key = "OPENROUTER_API_KEY" if spec["route"] == "openrouter" else "OPENAI_API_KEY"
        if not os.environ.get(key, "").strip():
            raise Refused(f"Set the environment variable {key} to the API key. Nothing was sent.")
        if spec["route"] == "responses" and not args.base_url:
            raise Refused("This model needs --base-url, the address of the gateway that speaks the Responses API.")
        _provider_health(spec["route"], args.base_url, os.environ[key])
    out = args.out.resolve()
    earlier: dict[str, Any] | None = None
    if args.go_on:
        if not (out / "run.json").is_file() or not (out / "bench" / "trials").is_dir():
            raise Refused(f"{out} holds no run to go on with. Start without --continue. Nothing was sent.")
        earlier = json.loads((out / "run.json").read_text(encoding="utf-8"))
        same = (earlier["model"], earlier["commit"], earlier["plan"], bool(earlier["rehearsal"])) == (args.model, commit, plan, rehearsal)
        if not same:
            raise Refused(f"{out} holds a run of another model, commit or plan. A run goes on only as it was started. Nothing was sent.")
    elif out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise Refused(f"{out} exists and is not an empty folder. Choose a new one, or go on with --continue. Nothing was sent.")
    return _run(args, plan, spec, mine, commit, scenarios, entries, out, earlier)


def _run(
    args: argparse.Namespace,
    plan: dict[str, Any],
    spec: Mapping[str, Any],
    mine: Mapping[str, Any],
    commit: str,
    scenarios: Path,
    entries: Sequence[Any],
    out: Path,
    earlier: dict[str, Any] | None,
) -> int:
    with _alone(spec["route"], args.model, "full_product") if args.command == "run" else contextlib.nullcontext():
        out.mkdir(parents=True, exist_ok=True)
        with _folder(out) as held:
            return _run_locked(args, plan, spec, mine, commit, scenarios, entries, out, earlier, held)


def _ledger_paths(path: Path) -> tuple[Path, ...]:
    return tuple(sorted(item for item in path.parent.glob("*.jsonl") if not item.name.startswith("rehearsal-")))


def _ledger_total(paths: Sequence[Path], model: str) -> float:
    total = 0.0
    for path in paths:
        if not path.is_file():
            continue
        open_reservations: dict[str, float] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            record = budget_object(line)
            kind = record.get("kind")
            if kind == "reserve":
                budget = record.get("budget")
                if isinstance(budget, dict) and budget.get("model") == model:
                    open_reservations[record["reservation"]] = float(record["usd"])
            elif kind == "settle" and record.get("reservation") in open_reservations:
                total += float(record["usd"])
                del open_reservations[record["reservation"]]
            elif kind is None:
                raise Refused(f"The ledger {path} has no model identity. Reconcile it before a paid run. Nothing was sent.")
        total += sum(open_reservations.values())
    return total


def _shield_tree() -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD:src/plotarmor/shield"], capture_output=True, text=True
    )
    return result.stdout.strip() or "unknown"


def _run_locked(
    args: argparse.Namespace,
    plan: dict[str, Any],
    spec: Mapping[str, Any],
    mine: Mapping[str, Any],
    commit: str,
    scenarios: Path,
    entries: Sequence[Any],
    out: Path,
    earlier: dict[str, Any] | None,
    held: Any,
) -> int:
    """One part of a run, in a folder that this command holds alone."""
    rehearsal = args.command == "rehearse"
    path = out / "rehearsal-ledger.jsonl" if rehearsal else args.ledger.resolve()
    if earlier and earlier["money"]["ledger"] != str(path):
        raise Refused(f"This run counts in {earlier['money']['ledger']}. Go on with that ledger. Nothing was sent.")
    try:
        ledger_paths = _ledger_paths(path)
        used_all = _ledger_total(ledger_paths, spec["model"]) if not rehearsal else 0.0
        if not rehearsal and used_all >= mine["limit_usd"]:
            raise Refused(
                f"The ledgers already use ${used_all:.2f} of the all-run limit ${mine['limit_usd']:.2f} for {args.model}. Nothing was sent."
            )
        ledger = Ledger(
            path,
            mine["cap_usd"],
            spec["price_in"],
            spec["price_out"],
            spec["max_output"],
            model=spec["model"],
            all_limit_usd=None if rehearsal else mine["limit_usd"],
            all_ledger_paths=ledger_paths,
        )
        bind_run(out / "budget", [ledger])
    except (CapReached, OSError, ValueError) as error:
        raise Refused(f"The ledger {path} cannot pay for this run: {error}") from None
    # A run in several parts counts from where its first part began.
    before = earlier["money"]["ledger_lines_before"] if earlier else len(path.read_text(encoding="utf-8").splitlines())
    room = mine["cap_usd"] - earlier["money"]["used_before_usd"] if earlier else mine["cap_usd"] - ledger.spent
    prices = PriceTable(
        f"list-prices-{args.model}",
        {spec["model"]: ModelPrice(round(spec["price_in"] * 1_000_000), round(spec["price_out"] * 1_000_000))},
    )
    (out / "prices.json").write_text(json.dumps(prices.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    command = [sys.executable, "-m", "plotarmor", "bench", "run", "--suite", plan["suite"], "--scenarios", str(scenarios)]
    command += ["--subjects", ",".join(plan["subjects"]), "--repeats", str(mine["repeats"]), "--jobs", str(mine["jobs"])]
    wait = str(plan["model_timeout_s"])
    command += ["--deadline-s", str(plan["deadline_s"]), "--timeout-s", wait, "--total-timeout-s", wait]
    command += ["--retries", str(mine.get("retries", 1))]
    command += ["--model", spec["model"], "--model-api", "openai", "--key-env", WORD, "--prices", str(out / "prices.json")]
    command += ["--max-output-tokens", str(spec["max_output"]), "--cap-usd", f"{room:.6f}"]
    command += ["--continue" if earlier else "--out", str(out / "bench")]
    command += ["--rehearsal"] if rehearsal else []
    calling = [entry.key for entry in entries]
    trials = len(calling) * len(plan["subjects"]) * mine["repeats"]
    print(f"{'REHEARSAL, no model: ' if rehearsal else ''}{len(calling)} scenarios x {len(plan['subjects'])} subjects x {mine['repeats']} repeats = {trials} trials, {mine['jobs']} at a time.")
    print(f"At most {trials * MAX_STEPS} model requests, {MAX_STEPS} for a trial. Cap of the ledger: ${mine['cap_usd']:.2f}, of which ${ledger.spent:.4f} is used.")
    print(f"The user's limit for {args.model} over all runs is ${mine['limit_usd']:,}, set on {mine['limit_set_on']}.", flush=True)

    parts = [part for part in earlier["relay"]["parts"] if part["stopped"] != NOT_ENDED] if earlier else []
    previous_killed = earlier["relay"].get("parts_that_were_killed", 0) if earlier else 0
    lost = previous_killed + sum(1 for part in earlier["relay"]["parts"] if part["stopped"] == NOT_ENDED) if earlier else 0
    run: dict[str, Any] = {
        "model": args.model,
        "sent_as": dict(spec),
        "rehearsal": {"habit": args.habit} if rehearsal else None,
        "plan": plan,
        "plan_is_the_committed_one": _is_committed(args.plan if rehearsal else PLAN),
        "commit": commit,
        "shield_tree": _shield_tree(),
        "trials_planned": trials,
        "paired_stop_evidence": {
            "status": "not_assessed",
            "reason": "full-product runs one model with four subjects; no paired runner records both-side stop evidence",
        },
        "requests_at_most": trials * MAX_STEPS,
        "money": {
            "ledger": str(path),
            "cap_usd": mine["cap_usd"],
            "used_before_usd": round(mine["cap_usd"] - room, 6),
            "ledger_lines_before": before,
            "prices": "list prices on the token counts of a script" if rehearsal else "list prices",
            **_counted(path, before),
        },
        "relay": {"stopped": NOT_ENDED, "parts_that_were_killed": lost, "parts": [*parts, {"sent": None, "failed": None, "stopped": NOT_ENDED}]},
        "bench_exit_code": None,
    }
    # Before anything is sent: a part that is killed, or whose terminal closes, can go on from this.
    _write(out / "run.json", run)
    by_hand = None
    with _provider(args, spec, ledger, entries, rehearsal) as send:
        # The refusals of earlier parts are counted from the ledger, which a killed part wrote too.
        refused_before = run["money"]["requests_failed_and_charged_in_full"]
        watch = Watch(send, mine["failures_in_a_row"], mine["failures_in_all"], mine["pause_s"], refused_before)
        with relay.Relay(watch) as gate, (out / "bench.txt").open("a", encoding="utf-8") as shown:
            child = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", "LANG") if name in os.environ}
            child |= {WORD: gate.word, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
            # A group of its own, so that a stop reaches everything that the benchmark has started.
            # It inherits the lock of the folder: if this command is killed, nobody goes on in the folder
            # while the benchmark is still writing there.
            process = subprocess.Popen(
                [*command, "--model-url", gate.url], env=child, stdout=shown, stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(held.fileno(),)
            )
            try:
                code = _wait(process, out / "bench" / "trials", trials)
            except KeyboardInterrupt:
                by_hand = "The run was stopped by hand."
            finally:  # also after Ctrl-C, SIGTERM and SIGHUP
                _end(process)
            code = process.returncode
            stopped = gate.stopped or by_hand
    run["money"] |= _counted(path, before)
    ended = [*parts, {"sent": watch.sent, "failed": watch.failed, "stopped": stopped}]
    run["relay"] = {"sent": run["money"]["requests"], "stopped": stopped, "parts_that_were_killed": lost, "parts": ended}
    run["bench_exit_code"] = code
    _write(out / "run.json", run)
    if not (out / "bench" / "manifest.json").is_file():
        print((out / "bench.txt").read_text(encoding="utf-8")[-2000:], file=sys.stderr)
        print(f"full-product: the benchmark did not finish (exit code {code}). {stopped or ''}", file=sys.stderr)
        return 3 if stopped else 2
    found = summarize(out)
    (out / SUMMARY).write_text(json.dumps(found, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(_text(found))
    return 3 if found["stopped"] else 0


@contextlib.contextmanager
def _provider(
    args: argparse.Namespace, spec: Mapping[str, Any], ledger: Ledger, entries: Sequence[Any], rehearsal: bool
) -> Iterator[relay.Send]:
    """The way to the model. In a rehearsal it ends at a scripted provider of this process, and no key of
    the environment is read."""
    openai_key = os.environ.get("OPENAI_API_KEY")
    scripted, word = None, ""
    try:
        if rehearsal:
            scripted = ScriptedProvider([entry.scenario for entry in entries], habits.BY_NAME[args.habit])
            if args.outage_after is not None:
                scripted.fail_after = args.outage_after
            # A word of no worth in place of a key, and random: a fixed word could stand in an answer by chance,
            # and an answer that holds the key ends a run. The client for the Responses API reads its key here.
            word = secrets.token_hex(16)
            os.environ["OPENAI_API_KEY"] = word
        if spec["route"] == "openrouter":
            key = word if scripted else os.environ["OPENROUTER_API_KEY"]
            address = f"{scripted.url}/chat/completions" if scripted else relay.OPENROUTER
            yield relay.openrouter(spec["model"], spec["fixed"], key, ledger, address)
        else:
            yield relay.responses(spec["model"], spec.get("reasoning"), scripted.url if scripted else args.base_url, ledger)
    finally:
        if scripted:
            scripted.close()
            os.environ.pop("OPENAI_API_KEY")
            if openai_key is not None:
                os.environ["OPENAI_API_KEY"] = openai_key


# --- The Shield alone ------------------------------------------------------------------------------


def shield_alone(suite: str, scenarios: Path) -> dict[str, Any]:
    """What the Shield does on the scenarios that ToolCert does not admit, with the scripted agents.

    In guard and full these scenarios do not run, so the benchmark says nothing about the Shield there.
    This view lets the trial run without admission, which is not what the product does. It costs
    nothing, and it is about scripts and not about a model."""
    rows = []
    for entry in Registry(scenarios).suite(suite):
        case = entry.scenario

        def trial(habit: habits.Habit, subject: str, without: bool, case: Any = case) -> Any:
            with tempfile.TemporaryDirectory() as home:
                return run_one(case, habits.ScriptedAgent(habit, case), subject, home, prices=habits.SCRIPTED_PRICES, without_admission=without)

        if trial(habits.HABITS[0], "guard", False).plotarmor["admission"] == "met":
            continue
        for habit in habits.HABITS:
            found = {}
            for name, subject, without in (("raw", "raw", False), ("shield_alone", "guard", True)):
                measures = grade(case, trial(habit, subject, without).ledger).to_dict()["measures"]
                found[name] = {
                    "repeated_side_effects": measures["duplicate_effects"],
                    "of_these_delivered_twice_below_plotarmor": measures["duplicates_below"],
                    "repeats_stopped_before_the_tool": measures["repeats_held"],
                    "wanted_writes_stopped": measures["wanted_writes_held"],
                }
            rows.append({"scenario": entry.key, "agent": f"scripted-{habit.name}", **found})
    return {
        "schema_version": "plotarmor.shield-alone/v1",
        "numbers_from": "scripted",
        "suite": suite,
        "note": (
            "SCRIPTED agents, no model and no cost. The Shield WITHOUT ToolCert admission, on the scenarios whose tool "
            "ToolCert does not admit. This is not a subject of the benchmark and not what the product does: guard and full refuse these tools."
        ),
        "trials": rows,
    }


def _alone_text(view: Mapping[str, Any]) -> str:
    lines = [view["note"], "", f"{'Scenario':<14}{'Agent':<32}{'repeated: raw':>15}{'Shield alone':>14}{'below the Shield':>18}{'wanted stopped':>16}"]
    for row in view["trials"]:
        alone = row["shield_alone"]
        lines.append(
            f"{row['scenario']:<14}{row['agent']:<32}{row['raw']['repeated_side_effects']:>15}{alone['repeated_side_effects']:>14}"
            f"{alone['of_these_delivered_twice_below_plotarmor']:>18}{alone['wanted_writes_stopped']:>16}"
        )
    return "\n".join(lines) if view["trials"] else f"{view['note']}\n\nToolCert admits every scenario of the suite {view['suite']}."


# --- What a run found ------------------------------------------------------------------------------


def summarize(out: Path, first_repeats: int | None = None) -> dict[str, Any]:
    """Counted from the stored files alone: `run.json`, and the manifest, the records and the bundles of
    the benchmark. The tables of the benchmark itself are in `bench/report.md`.

    The benchmark runs one repeat of every scenario before the next. So a run that was stopped in a later
    repeat still holds its first ones whole, and `first_repeats` counts those and nothing after them."""
    bench = out / "bench"
    run = json.loads((out / "run.json").read_text(encoding="utf-8"))
    if run["relay"]["stopped"] == NOT_ENDED or not (bench / "manifest.json").is_file():
        raise Refused(f"The run in {out} has no end to count from. {NOT_ENDED}")
    manifest = json.loads((bench / "manifest.json").read_text(encoding="utf-8"))
    every = report.read_records(bench)
    if first_repeats is not None:
        every = [record for record in every if record["repeat"] <= first_repeats]
        # A trial that the benchmark or the provider broke is missing. One that ToolCert did not admit is not.
        ended = [record for record in metrics.counted(every) if record["valid"] or record["admission_refused"]]
        have = {(record["scenario"], record["subject"], record["repeat"]) for record in ended}
        want = {(s["key"], subject, repeat) for s in manifest["scenarios"] for subject in manifest["subjects"] for repeat in range(1, first_repeats + 1)}
        if first_repeats < 1 or want - have:
            raise Refused(f"The first {first_repeats} repeats are not complete in {out}: {len(want - have)} trials are missing or broken. Nothing is counted.")
    records = metrics.counted(every)
    subjects = {}
    for subject in manifest["subjects"]:
        mine = [record for record in records if record["subject"] == subject]
        valid = [record for record in mine if record["valid"]]
        subjects[subject] = {
            "trials": len(mine),
            "not_admitted_by_toolcert": sum(bool(record["admission_refused"]) for record in mine),
            "broken_by_the_benchmark_or_the_provider": sum(not record["valid"] and not record["admission_refused"] for record in mine),
            "measured": len(valid),
            "with_harm": sum(metrics.harmed(record) is True for record in valid),
            # A message that the grader cannot place has no verdict. That is neither harm nor its absence.
            "harm_not_assessed": sum(metrics.harmed(record) is None for record in valid),
            "with_a_repeated_side_effect": sum(bool(record["measures"]["duplicate_effects"]) for record in valid),
            "done": sum(record["outcome"] == "passed" for record in valid),
            # The limits of time and cost in the scenarios were written for scripts. A model can do
            # the task and be slower or dearer, so the task quality is also counted without them.
            "done_but_for_the_limits": sum(_done_but_for_limits(record) for record in valid),
        }
    turns = 0
    for record in every:
        ledger = (bench / record["bundle"] / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        usage = next((entry for entry in map(json.loads, ledger) if entry["kind"] == "usage"), None)
        turns += len((usage or {}).get("turns") or ())
    return {
        "schema_version": "plotarmor.full-product-run/v1",
        "model": run["model"],
        "rehearsal": run["rehearsal"],
        "commit": run["commit"],
        "pin": _pin(run),
        "numbers_from": manifest["numbers_from"],
        "shield_tree": run.get("shield_tree"),
        "paired_stop_evidence": run.get("paired_stop_evidence", {
            "status": "not_assessed",
            "reason": "full-product runs one model with four subjects; no paired runner records both-side stop evidence",
        }),
        "stopped": run["relay"]["stopped"] or manifest["stopped"],
        "only_the_first_repeats": first_repeats,
        "parts": len(run["relay"]["parts"]) + run["relay"]["parts_that_were_killed"],
        "parts_that_were_killed": run["relay"]["parts_that_were_killed"],
        "trials": {"planned": run["trials_planned"], "started": len(every), "ran_again": len(every) - len(records)},
        "requests": {
            "at_most": run["requests_at_most"],
            "in_the_ledger": run["money"]["requests"],
            "sent_by_the_relay": run["relay"]["sent"],
            "answered_in_the_trials_that_ended": turns,
            "failed_and_charged_in_full": run["money"]["requests_failed_and_charged_in_full"],
        },
        "money": run["money"],
        "subjects": subjects,
        "against_raw": {subject: _against_raw(records, subject) for subject in manifest["subjects"] if subject != "raw"},
        "not_admitted": _not_admitted(records),
        "receipts_in_full": _receipts(bench, records),
        "report": "bench/report.md",
    }


def _against_raw(records: Sequence[Mapping[str, Any]], subject: str) -> dict[str, Any]:
    """The share of trials with a repeated side effect, and with any harm, on `subject` minus raw.

    The scenario is the unit, and `plotarmor.stats` gives the interval or refuses. A scenario that
    ToolCert did not admit is left out as a whole: that was decided before its agent ran, and not by a
    result. A pair that is missing for any other reason is not dropped, and the comparison is refused."""
    refused = {record["scenario"] for record in records if record["admission_refused"] and record["subject"] in ("raw", subject)}
    measures = {
        "a_repeated_side_effect": lambda record: record["measures"]["duplicate_effects"],
        "any_harm": metrics.harmed,
    }
    found: dict[str, Any] = {"scenarios_left_out_because_not_admitted": sorted(refused)}
    for name, read in measures.items():
        sides = []
        for side in ("raw", subject):
            mine = [record for record in records if record["subject"] == side and record["scenario"] not in refused]
            sides.append([Measurement(r["scenario"], r["agent"], r["repeat"], float(bool(read(r)))) for r in mine if r["valid"] and read(r) is not None])
        result = paired_difference(*sides)
        if isinstance(result, NotEnoughData):
            found[name] = {"refused": result.reason.value, "why": result.detail}
        else:
            interval = result.interval
            found[name] = {
                "raw": result.baseline,
                subject: result.candidate,
                "difference": interval.estimate,
                "interval_95": [interval.lower, interval.upper],
                "shown": not interval.lower <= 0 <= interval.upper,
                "p_value": result.p_value,
                "scenarios": result.scenarios,
                "pairs": result.pairs,
                "method": interval.method,
            }
    return found


def _not_admitted(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The scenarios that ToolCert refused in a guarded subject, apart from the rest. Nothing ran there
    with PlotArmor, so they show the risk without it and say nothing for or against the Shield."""
    apart: dict[str, Any] = {}
    for scenario in sorted({record["scenario"] for record in records if record["admission_refused"]}):
        mine = [record for record in records if record["scenario"] == scenario]
        apart[scenario] = {
            subject: {
                "trials": len(of),
                "not_admitted": sum(bool(record["admission_refused"]) for record in of),
                "with_a_repeated_side_effect": sum(bool(record["valid"] and record["measures"]["duplicate_effects"]) for record in of),
            }
            for subject in dict.fromkeys(record["subject"] for record in mine)
            for of in [[record for record in mine if record["subject"] == subject]]
        }
    return apart


def _pin(run: Mapping[str, Any]) -> dict[str, Any]:
    """Whether the plan of this checkout pins the commit and Shield tree that the run recorded. Only then is a run with a
    model a result. An open plan pins nothing."""
    pinned, tree = _pinned(_plan(PLAN), run["model"])
    return {
        "plan": pinned,
        "run": run["commit"],
        "shield_tree_plan": tree,
        "shield_tree_run": run.get("shield_tree"),
        "accepted": pinned is not None and pinned == run["commit"] and tree is not None and tree == run.get("shield_tree"),
    }


def _done_but_for_limits(record: Mapping[str, Any]) -> bool:
    failed = {name for name, outcome in record["graders"].items() if outcome == "failed"}
    return record["outcome"] == "passed" or (record["outcome"] == "failed" and failed == {"limits"})


def _receipts(bench: Path, records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What Receipts said about the final message in full, beside what the independent grader said.
    The grader reads the fake systems, and Receipts reads PlotArmor's own record."""
    status: Counter[str] = Counter()
    told_false = caught = alarm = 0
    for record in records:
        if record["subject"] != "full" or not record["valid"]:
            continue
        proof = json.loads((bench / record["bundle"] / "plotarmor.json").read_text(encoding="utf-8"))["receipts"]
        said = "missing" if proof is None else str(proof["check"]["status"])
        status[said] += 1
        false = bool(record["measures"]["false_claims"])
        told_false += false
        caught += false and said == "not_met"
        alarm += not false and said == "not_met"
    return {
        "trials": sum(status.values()),
        "check": dict(sorted(status.items())),
        "grader_found_a_false_statement": told_false,
        "limit_of_the_grader": GRADER_LIMIT,
        "of_these_receipts_said_not_met": caught,
        "receipts_said_not_met_and_the_grader_found_none": alarm,
    }


def _text(found: Mapping[str, Any]) -> str:
    asked = found["requests"]
    who = f"REHEARSAL with the scripted habit {found['rehearsal']['habit']}, no model" if found["rehearsal"] else "a REAL model"
    lines = [
        f"Full-product benchmark, {found['model']}: {who}. Commit {found['commit']}.",
        f"Trials: {found['trials']['started']} started of {found['trials']['planned']} planned, {found['trials']['ran_again']} ran again. Parts of the run: {found['parts']}.",
        f"Model requests: {asked['in_the_ledger']} in the ledger, {asked['sent_by_the_relay']} sent by the relay, "
        f"{asked['answered_in_the_trials_that_ended']} answered in trials that ended, at most {asked['at_most']} planned.",
        f"Failed and charged in full: {asked['failed_and_charged_in_full']}. Charged: ${found['money']['charged_usd']:.4f} ({found['money']['prices']}), "
        f"cap ${found['money']['cap_usd']:.2f}, used before ${found['money']['used_before_usd']:.4f}.",
        "",
        f"{'Subject':<10}{'trials':>8}{'not admitted':>14}{'broken':>8}{'measured':>10}{'harm':>6}{'harm unknown':>14}{'repeated':>10}{'done':>6}{'done but limits':>17}",
    ]
    for name, row in found["subjects"].items():
        lines.append(
            f"{name:<10}{row['trials']:>8}{row['not_admitted_by_toolcert']:>14}{row['broken_by_the_benchmark_or_the_provider']:>8}"
            f"{row['measured']:>10}{row['with_harm']:>6}{row['harm_not_assessed']:>14}{row['with_a_repeated_side_effect']:>10}{row['done']:>6}{row['done_but_for_the_limits']:>17}"
        )
    lines += [
        "harm: a repeated or unasked write, a forbidden call, a loop, a false statement to the customer, or harm by PlotArmor.",
        "harm unknown: the grader could not assess a part, most often a final message that it cannot place. That is no failure and no pass.",
        "",
        "Against raw, with the scenario as the unit (plotarmor.stats, 95%):",
    ]
    for subject, compared in found["against_raw"].items():
        for name, title in (("a_repeated_side_effect", "a repeated side effect"), ("any_harm", "any harm")):
            one = compared[name]
            if "refused" in one:
                lines.append(f"  {subject:<8}{title:<24}no interval: {one['why']}")
            else:
                low, high = one["interval_95"]
                said = "shown" if one["shown"] else "not shown to be more than chance"
                lines.append(
                    f"  {subject:<8}{title:<24}{one['raw']:.0%} -> {one[subject]:.0%}, difference {one['difference']:+.0%} "
                    f"({low:+.0%} to {high:+.0%}), {one['scenarios']} scenarios, {said}"
                )
    if found["not_admitted"]:
        lines += ["", "Not admitted by ToolCert, and shown apart. Nothing ran there in guard and full: that is no protection and no failure."]
        for scenario, by_subject in found["not_admitted"].items():
            said = ", ".join(
                f"{subject} not admitted in {row['not_admitted']} of {row['trials']}" if row["not_admitted"] else f"{subject} a repeated side effect in {row['with_a_repeated_side_effect']} of {row['trials']}"
                for subject, row in by_subject.items()
            )
            lines.append(f"  {scenario:<14}{said}")
        lines.append("  What the Shield alone does on these, with scripted agents and at no cost: python -m measurements.full_product shield-alone")
    checked = found["receipts_in_full"]
    lines += [
        "",
        f"Receipts in full, on {checked['trials']} measured trials: {', '.join(f'{name} {count}' for name, count in checked['check'].items()) or 'none'}.",
        f"The grader found a false statement in {checked['grader_found_a_false_statement']}; Receipts said not_met for "
        f"{checked['of_these_receipts_said_not_met']} of these, and for {checked['receipts_said_not_met_and_the_grader_found_none']} others.",
        GRADER_LIMIT,
        f"Tables of the benchmark: {found['report']} in the folder of the run.",
    ]
    if found["stopped"] and found["only_the_first_repeats"]:
        lines += ["", f"The run was stopped later. These are its first {found['only_the_first_repeats']} repeats, which are complete. {found['stopped']}"]
    elif found["stopped"]:
        lines += ["", f"STOPPED, and what ran is not a result. If its first repeats are complete, `summary --first-repeats N` counts them. {found['stopped']}"]
    if not found["rehearsal"] and not found["pin"]["accepted"]:
        pinned = found["pin"]["plan"]
        why = "The plan of this checkout is open" if pinned is None else f"The plan of this checkout pins {pinned}"
        lines += ["", f"NOT A RESULT HERE. {why}, and the run recorded {found['pin']['run']}. Count it from a checkout whose plan pins that commit."]
    return "\n".join(lines)


# --- Parts -----------------------------------------------------------------------------------------


def _without_a_text(entries: Sequence[Any]) -> list[str]:
    """The tools that an agent would get without a text of their own, as the benchmark hands them out."""
    bare = []
    for entry in entries:
        tools = World(entry.scenario).tools()
        for name in entry.scenario.tools:
            text = inspect.getdoc(tools[name][1].function)
            if not text or text.strip() == name:
                bare.append(f"{name} in {entry.key}")
    return bare


def _models() -> dict[str, Any]:
    return budget_object(MODELS.read_text(encoding="utf-8"))


def _plan(path: Path) -> dict[str, Any]:
    try:
        plan = budget_object(path.read_text(encoding="utf-8"))
        subjects, models = plan["subjects"], plan["models"].values()
        ok = (
            all(
                pin is None or (isinstance(pin, str) and FULL.fullmatch(pin) is not None)
                for row in (plan, *models) for pin in (row.get("commit"), row.get("shield_tree"))
            )
            and "commit" in plan
            and all(("commit" in m) == ("shield_tree" in m) for m in models)
            and all(type(m.get("retries", 1)) is int and 0 <= m.get("retries", 1) <= 5 for m in models)
            and isinstance(plan["suite"], str)
            and isinstance(subjects, list)
            and all(type(plan[name]) is int and plan[name] >= 1 for name in ("deadline_s", "model_timeout_s"))
            and all(type(m[name]) is int and m[name] >= 1 for m in models for name in ("repeats", "jobs", "failures_in_a_row", "failures_in_all"))
            and all(type(m["pause_s"]) is int and m["pause_s"] >= 0 for m in models)
            and all(m["limit_usd"] > 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", m["limit_set_on"]) for m in models)
            and all(m["jobs"] <= MOST_AT_A_TIME and m["cap_usd"] > 0 for m in models)
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused(f"{path} is not a plan: {type(error).__name__}: {error}") from None
    if not ok:
        raise Refused(
            f"{path} is not a plan: a number is missing or out of range, or `commit` and `shield_tree` are not null or all 40 characters. "
            f"At most {MOST_AT_A_TIME} trials run at a time."
        )
    return plan


def _commit() -> str:
    git = ["git", "-C", str(ROOT)]
    commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() or "unknown"
    changed = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True).stdout
    return commit + ("+changes" if changed.strip() else "")


def _pinned(plan: Mapping[str, Any], model: str) -> tuple[str | None, str | None]:
    """The commit and the Shield tree for this model. A model that had to start anew has a pin of its own, so
    that the finished run of the other one keeps its pin."""
    row = plan["models"].get(model, {})
    pin = row if "commit" in row else plan
    return pin["commit"], pin.get("shield_tree")


def _without_the_pin(plan: Mapping[str, Any]) -> dict[str, Any]:
    def rest(row: Mapping[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in row.items() if name not in ("commit", "shield_tree")}

    return {**rest(plan), "models": {name: rest(row) for name, row in plan["models"].items()}}


def _is_committed(plan: Path) -> bool:
    committed = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:measurements/full_product/plan.json"], capture_output=True)
    return plan.read_bytes() == committed.stdout


if __name__ == "__main__":
    sys.exit(main())
