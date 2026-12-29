"""The only way from SafeRetry-Bench to OpenRouter or the released Google models.

The benchmark gets the address of a small server on this machine and a random word in place of the key. The
server is the one of ACID-Bench. Before each request, its OpenRouter or Google gate checks the model
and reserves the largest possible cost in a ledger. A budget stop prevents further requests.

The OpenRouter settings come from `measurements/tau2/models.json`. The Google settings come from
`measurements/full_product/models.json`. Records describe these pinned settings.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from measurements import google, openrouter
from measurements.acid_bench import relay
from measurements.benchmark import _ledger_paths
from measurements.full_product.upstream import ScriptedProvider
from measurements.responses_bridge import CapReached, Ledger, bind_run, budget_object
from plotarmor.models import ModelResponse, TokenUsage, ToolCall

MODELS = Path(__file__).resolve().parents[1] / "tau2" / "models.json"
GOOGLE_MODELS = Path(__file__).resolve().parents[1] / "full_product" / "models.json"
GOOGLE_NAMES = frozenset({"flash-lite-3.5", "flash-lite-3.1"})
LEDGER_ENV = "PLOTARMOR_SAFERETRY_LEDGER"
KEY = "OPENROUTER_API_KEY"
SEND_TO = relay.OPENROUTER
RPM = 150  # only the pace, as in the runs of 28 December 2026
OURS = ("--config", "--models", "--base-url")


def run(
    name: str, cap_usd: float, ledger_file: Path | None, out: Path, theirs: list[str], benchmark: Callable[[], int], *,
    rehearsal: bool = False,
) -> int:
    """Start `benchmark` with `theirs` as its options, among them `--out`, and one model that it can reach. The
    result is 3 if it was stopped."""
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for option in OURS:
        options.add_argument(option)
    given = options.parse_known_args(theirs)[0]
    if taken := [option for option in OURS if getattr(given, option[2:].replace("-", "_")) is not None]:
        raise SystemExit(f"saferetry: with --model, {', '.join(taken)} comes from the pinned settings. Leave it out")

    is_google = name in GOOGLE_NAMES
    models = GOOGLE_MODELS if is_google else MODELS
    about = budget_object(models.read_text(encoding="utf-8")).get(name)
    if not isinstance(about, dict) or about["route"] != ("google" if is_google else "openrouter"):
        raise SystemExit(f"saferetry: {name} is no model of OpenRouter in {MODELS}. Astra goes through the bridge")
    if rehearsal and not is_google:
        raise SystemExit("saferetry: --rehearse requires a released Google model")
    if is_google and not 0 < cap_usd <= 4.50:
        raise SystemExit("saferetry: Google has a maximum cap of $4.50 for one paired run")
    check = google.check if is_google else openrouter.check
    try:
        check(
            google.URL if is_google else relay.OPENROUTER,
            {"model": about["model"], **about["fixed"]}, output_limit=about["max_output"],
        )
    except openrouter.NotAllowed as error:
        raise SystemExit(f"saferetry: {error}") from error
    key_name = "GEMINI_API_KEY" if is_google else KEY
    key = secrets.token_hex(16) if rehearsal else os.environ.get(key_name)
    if not key:
        raise SystemExit(f"saferetry: set {key_name}")

    folder = out.resolve().parent
    if is_google and ledger_file is None and not rehearsal:
        raise SystemExit("saferetry: give --ledger in the shared Google ledger folder")
    file = (ledger_file or folder.with_name(f"{folder.name}.ledger.jsonl")).resolve()
    if rehearsal:
        file = file.with_name(f"rehearsal-{file.name}")
    elif is_google and (file.suffix != ".jsonl" or file.name.startswith("rehearsal-")):
        raise SystemExit("saferetry: Google needs a .jsonl ledger without the rehearsal- prefix")
    if file.is_relative_to(folder):
        raise SystemExit(f"saferetry: keep the ledger outside {folder}, which holds the runs that it pays for")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        ledger = Ledger(
            file, cap_usd, about["price_in"], about["price_out"], about["max_output"], model=about["model"],
            route="google" if is_google else None,
            all_limit_usd=google.LIMIT_USD if is_google and not rehearsal else None,
            all_ledger_paths=_ledger_paths(file) if is_google else (),
        )
        bind_run(folder, [ledger])
    except (CapReached, OSError, ValueError) as error:
        raise SystemExit(f"saferetry: cannot go on with this budget: {error}") from error

    before, arguments = dict(os.environ), sys.argv
    try:
        with contextlib.ExitStack() as stack:
            address = google.URL if is_google else SEND_TO
            if rehearsal:
                scripted = _Rehearsal()
                stack.callback(scripted.close)
                address = f"{scripted.url}/chat/completions"
            send = relay.openrouter(about["model"], about["fixed"], key, ledger, address, google=is_google, rehearsal=rehearsal)
            way = stack.enter_context(relay.Relay(send))
            made = stack.enter_context(tempfile.TemporaryDirectory())
            config = Path(made, "models.json")
            config.write_text(json.dumps({"models": [_theirs(about)]}), encoding="utf-8")
            for variable in (key_name, "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "GATEWAY_API_KEY", "ANTHROPIC_API_KEY"):
                os.environ.pop(variable, None)
            os.environ.pop(LEDGER_ENV, None)
            if is_google:
                os.environ[LEDGER_ENV] = str(file)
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


class _Rehearsal(ScriptedProvider):
    """Two synthetic calls test signatures; a final failed outcome makes no quality claim."""

    def __init__(self) -> None:
        super().__init__([], {})
        self.google = True

    def _answer(self, task: str, results: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]]) -> ModelResponse:
        if results:
            calls = (ToolCall("", "finish", {"outcome": "failed", "summary": "Synthetic rehearsal only."}),)
        else:
            reads = [tool["name"] for tool in tools if tool["name"].startswith(("list", "get", "check", "read"))]
            name = reads[0] if reads else next(tool["name"] for tool in tools if tool["name"] not in ("finish", "ask_user"))
            calls = (ToolCall("", name, {"rehearsal_call": 1}), ToolCall("", name, {"rehearsal_call": 2}))
        return ModelResponse(tool_calls=calls, finish_reason="tool_calls", usage=TokenUsage(2, 3))


def _theirs(about: dict[str, object]) -> dict[str, object]:
    """The same settings in the form of their configuration file, which is also what they keep with each run."""
    fixed = about["fixed"]
    assert isinstance(fixed, dict)
    if about["route"] == "google":
        return {
            "id": about["model"], "max_tokens": fixed["max_tokens"], "reasoning_effort": fixed["reasoning_effort"],
            "price_per_mtok": {"prompt": about["price_in"], "completion": about["price_out"]}, "rpm": RPM,
        }
    return {
        "id": about["model"],
        "provider": fixed["provider"]["order"][0],
        "reasoning": fixed["reasoning"],
        "max_tokens": fixed["max_tokens"],
        "price_per_mtok": {"prompt": about["price_in"], "completion": about["price_out"]},
        "rpm": RPM,
    }
