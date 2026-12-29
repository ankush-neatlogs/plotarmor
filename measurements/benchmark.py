"""Shared benchmark plans, CLI arguments, ledger counts and machine-wide locks."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from measurements.responses_bridge import budget_object
from plotarmor.bench import habits

# One run at a time for each provider.
LOCKS = {"openrouter": "openrouter-{model}-{benchmark}.lock", "responses": "astra-gateway.lock", "google": "google.lock"}
LOCK_ROOT = Path(tempfile.gettempdir()) / "plotarmor-full-product-locks"
MOST_AT_A_TIME = 4  # more trials of a model at a time make a provider fail more often, and each failure is charged
FULL = re.compile(r"[0-9a-f]{40}")


class Refused(Exception):
    """The run cannot start. Nothing was sent."""


def add_commands(commands: Any, plan_path: Path, names: list[str], scenarios: Path, *, broad: bool = False) -> None:
    real = commands.add_parser("run", help="a run that costs money")
    real.add_argument("--model", required=True, choices=names)
    real.add_argument("--commit", required=True, metavar="PIN", help="the pinned commit, all 40 characters. The checkout must be at it")
    real.add_argument(
        "--plan", type=Path, default=plan_path, required=broad,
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
    if broad:
        dry.set_defaults(habit="right")
    else:
        dry.add_argument("--habit", default="retries-new-key", choices=list(habits.BY_NAME), help="default: %(default)s")
    dry.add_argument("--plan", type=Path, default=plan_path, help="another plan, to try something small")
    dry.add_argument("--scenarios", type=Path, default=None if broad else scenarios)
    dry.add_argument("--outage-after", type=int, metavar="N", help="the provider refuses every request after the first N")
    dry.add_argument("--continue", dest="go_on", action="store_true", help="go on in FOLDER with a rehearsal that was stopped")
    for parser in (real, dry):
        parser.add_argument("--trials", type=int, metavar="N", help="pilot only: N observe trials of the first scenario; never a benchmark result")
    again = commands.add_parser("summary", help="count a finished run again from its files")
    again.add_argument("out", type=Path)
    again.add_argument("--first-repeats", type=int, metavar="N", help="count only the first N repeats, which must be complete: for a run that was stopped later")

    if broad:
        for parser in (real, dry):
            parser.add_argument("--half", required=True, choices=("open", "locked"))
        real.add_argument("--scenarios", type=Path, help="External folder for the locked half only")
        again.add_argument("--plan", type=Path, default=plan_path)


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
    requests = failed = inputs = outputs = thinking = 0
    charged = 0.0
    with path.open(encoding="utf-8") as lines:
        for index, line in enumerate(lines):
            if index < before:
                continue
            record = budget_object(line)
            requests += record.get("kind") == "reserve"
            if record.get("kind") == "settle":
                failed += not record["known"]
                charged += record["usd"]
                inputs += record.get("input_tokens", 0)
                outputs += record.get("output_tokens", 0)
                thinking += record.get("thinking_tokens", 0)
    return {
        "requests": requests, "requests_failed_and_charged_in_full": failed, "charged_usd": round(charged, 6),
        "input_tokens": inputs, "output_tokens": outputs, "thinking_tokens": thinking,
    }


def _ledger_paths(path: Path) -> tuple[Path, ...]:
    return tuple(sorted(item for item in path.parent.glob("*.jsonl") if not item.name.startswith("rehearsal-")))


def _ledger_total(paths: Sequence[Path], model: str, *, route: str | None = None) -> float:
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
                if isinstance(budget, dict) and (budget.get("route") == route if route else budget.get("model") == model):
                    open_reservations[record["reservation"]] = float(record["usd"])
            elif kind == "settle" and record.get("reservation") in open_reservations:
                total += float(record["usd"])
                del open_reservations[record["reservation"]]
            elif kind is None:
                raise Refused(f"The ledger {path} has no model identity. Reconcile it before a paid run. Nothing was sent.")
        total += sum(open_reservations.values())
    return total


def _plan(path: Path, half: str | None = None) -> dict[str, Any]:
    try:
        plan = budget_object(path.read_text(encoding="utf-8"))
        if half is not None:
            pins = plan.pop("pins")
            if half not in ("open", "locked") or set(pins) != {"open", "locked"}:
                raise ValueError("the plan needs an open pin and a locked pin")
            pin = pins[half]
            if set(pin) != {"commit", "shield_tree"} or any(
                "commit" in row or "shield_tree" in row for row in plan["models"].values()
            ):
                raise ValueError("broad needs a single commit and Shield tree per half")
            if plan["suite"] != "broad" or plan["subjects"] != ["observe", "full"]:
                raise ValueError("broad needs observe and full, in that order")
            if half == "open":
                plan.pop("locked_half_sha256")
                for row in plan["models"].values():
                    row["cap_usd"] = row.get("open_cap_usd", row["cap_usd"])
            plan.update(suite=f"broad-{half}", half=half, commit=pin["commit"], shield_tree=pin["shield_tree"])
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
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Refused(f"{path} is not a plan: {type(error).__name__}: {error}") from None
    if not ok:
        raise Refused(
            f"{path} is not a plan: a number is missing or out of range, or `commit` and `shield_tree` are not null or all 40 characters. "
            f"At most {MOST_AT_A_TIME} trials run at a time."
        )
    return plan


def _pinned(plan: Mapping[str, Any], model: str) -> tuple[str | None, str | None]:
    """The commit and the Shield tree for this model. A model that had to start anew has a pin of its own, so
    that the finished run of the other one keeps its pin."""
    row = plan["models"].get(model, {})
    pin = row if "commit" in row else plan
    return pin["commit"], pin.get("shield_tree")


def _without_the_pin(plan: Mapping[str, Any]) -> dict[str, Any]:
    def rest(row: Mapping[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in row.items() if name not in ("commit", "shield_tree")}

    body = rest(plan)
    if body.get("half") == "locked":
        body.pop("locked_half_sha256", None)
    return {**body, "models": {name: rest(row) for name, row in plan["models"].items()}}
