"""The only way from SafeRetry-Bench to a model of OpenRouter.

The benchmark gets the address of a small server on this machine and a random word in place of the key. The
server is the one of ACID-Bench: before each request it asks `measurements.openrouter` if the model may be
called, and holds the largest possible cost in a ledger on the disk. After a refusal nothing more is sent.

The settings of the model come from `measurements/tau2/models.json` and from nowhere else, so what a record
says about its model is what was sent.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from measurements import openrouter
from measurements.acid_bench import relay
from measurements.responses_bridge import CapReached, Ledger, bind_run, budget_object

MODELS = Path(__file__).resolve().parents[1] / "tau2" / "models.json"
KEY = "OPENROUTER_API_KEY"
SEND_TO = relay.OPENROUTER
RPM = 150  # only the pace, as in the runs of 28 December 2026
OURS = ("--config", "--models", "--base-url")


def run(name: str, cap_usd: float, ledger_file: Path | None, theirs: list[str], benchmark: Callable[[], int]) -> int:
    """Start `benchmark` with `theirs` as its options and one model that it can reach. 3 if it was stopped."""
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    options.add_argument("--out", type=Path)
    for option in OURS:
        options.add_argument(option)
    given = options.parse_known_args(theirs)[0]
    if given.out is None:
        raise SystemExit("saferetry: name a file of its own with --out")
    if taken := [option for option in OURS if getattr(given, option[2:].replace("-", "_")) is not None]:
        raise SystemExit(f"saferetry: with --model, {', '.join(taken)} comes from the pinned settings. Leave it out")

    about = budget_object(MODELS.read_text(encoding="utf-8")).get(name)
    if not isinstance(about, dict) or about["route"] != "openrouter":
        raise SystemExit(f"saferetry: {name} is no model of OpenRouter in {MODELS}. Astra goes through the bridge")
    try:
        openrouter.check(
            relay.OPENROUTER, {"model": about["model"], **about["fixed"]}, output_limit=about["max_output"]
        )
    except openrouter.NotAllowed as error:
        raise SystemExit(f"saferetry: {error}") from error
    key = os.environ.get(KEY)
    if not key:
        raise SystemExit(f"saferetry: set {KEY}")

    folder = given.out.resolve().parent
    file = (ledger_file or folder.with_name(f"{folder.name}.ledger.jsonl")).resolve()
    if file.is_relative_to(folder):
        raise SystemExit(f"saferetry: keep the ledger outside {folder}, which holds the runs that it pays for")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        ledger = Ledger(file, cap_usd, about["price_in"], about["price_out"], about["max_output"], model=about["model"])
        bind_run(folder, [ledger])
    except (CapReached, OSError, ValueError) as error:
        raise SystemExit(f"saferetry: cannot go on with this budget: {error}") from error

    before, arguments = dict(os.environ), sys.argv
    send = relay.openrouter(about["model"], about["fixed"], key, ledger, SEND_TO)
    try:
        with relay.Relay(send) as way, tempfile.TemporaryDirectory() as made:
            config = Path(made, "models.json")
            config.write_text(json.dumps({"models": [_theirs(about)]}), encoding="utf-8")
            del os.environ[KEY]
            os.environ["OPENAI_API_KEY"] = way.word
            sys.argv = ["run.py", *theirs, "--config", str(config), "--base-url", way.url]
            ended = benchmark()
    finally:
        os.environ.clear()
        os.environ.update(before)
        sys.argv = arguments
        print(f"saferetry: ${ledger.spent:.4f} at list prices, over all runs of {file}", file=sys.stderr)
    if way.stopped is not None:
        print(f"saferetry: STOPPED. The runs that were not finished are not saved. {way.stopped}", file=sys.stderr)
        return 3
    return ended


def _theirs(about: dict[str, object]) -> dict[str, object]:
    """The same settings in the form of their configuration file, which is also what they keep with each run."""
    fixed = about["fixed"]
    assert isinstance(fixed, dict)
    return {
        "id": about["model"],
        "provider": fixed["provider"]["order"][0],
        "reasoning": fixed["reasoning"],
        "max_tokens": fixed["max_tokens"],
        "price_per_mtok": {"prompt": about["price_in"], "completion": about["price_out"]},
        "rpm": RPM,
    }
