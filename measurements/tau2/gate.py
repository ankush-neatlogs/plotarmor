"""Start a benchmark so that it can reach a model only through this gate.

    OPENROUTER_API_KEY=... python measurements/tau2/gate.py --ledgers FOLDER --cap deepseek-1214=8 -- COMMAND ...
    OPENROUTER_API_KEY=... OPENAI_API_KEY=... python measurements/tau2/gate.py --ledgers FOLDER \\
        --cap astra=150 --cap deepseek-1214=1 --responses-url http://127.0.0.1:18765/v1 -- COMMAND ...

tau2-bench calls models through litellm, which has a client of its own for each provider, and it has
default models for its judges that no option sets. So a gate inside one client can be gone around. This one
cannot, because the benchmark does not get the keys:

- The gate keeps the keys and starts COMMAND without them. The addresses that litellm reads for OpenAI,
  OpenRouter and Anthropic all point to the gate, with a random word in place of a key.
- A request passes only if it is a chat completion for a model that has a `--cap` in this run. The models
  are those of `models.json`, and each one through OpenRouter must also be listed in
  `measurements.openrouter`. The request is sent on with the real key and with what `models.json` fixes
  for the model: the provider, no reasoning and the longest answer.
- Anything else is refused, and the run is stopped: a judge with a default model, another path, a
  fallback model, a stream, and the request that could pass the cap of its model. A refusal of the
  provider that every conversation would get stops the run too. What the provider said is shown without
  the key.

Each model has its own ledger in FOLDER, at list prices, which counts over all runs. A model of the local
proxy speaks only the Responses API with streaming. `measurements.responses_bridge` translates, and an
option that it cannot translate, such as a temperature, is refused.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]  # this is run as a script, from any folder

from measurements import openrouter  # noqa: E402
from measurements.responses_bridge import (  # noqa: E402
    CapReached,
    ChatClient,
    Ledger,
    ProviderError,
    bind_run,
    budget_object,
    exact_price,
    same_settings,
)
from plotarmor.contract import loads  # noqa: E402
from plotarmor.models.http import _hide  # noqa: E402

OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
MODELS = Path(__file__).with_name("models.json")
ADDRESSES = ("OPENAI_BASE_URL", "OPENAI_API_BASE", "OPENROUTER_API_BASE", "ANTHROPIC_API_BASE", "ANTHROPIC_BASE_URL")
KEYS = ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY")
SECRET = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIALS")
FOR_ALL = {401, 402, 403, 404}  # the key, the money or the model, and never one conversation alone
PASSING = {408, 409, 429}
Answer = tuple[int, dict[str, Any]]


class Refused(Exception):
    """The request is not sent, and the run ends."""


@dataclass(frozen=True)
class Model:
    name: str
    route: str  # "openrouter" or "responses"
    fixed: Mapping[str, Any]  # sent with every request, whatever the benchmark asks for
    ledger: Ledger


class Gate:
    def __init__(self, models: Mapping[str, Model], responses_url: str | None = None, openrouter_url: str = OPENROUTER) -> None:
        self.models, self.responses_url, self.openrouter_url = models, responses_url, openrouter_url
        self.word = secrets.token_hex(16)  # the benchmark's key, which is worth nothing elsewhere
        self.stopped: str | None = None  # why the run must end
        self._has_worked = False

    def answer(self, path: str, word: str | None, raw: bytes) -> Answer:
        """The status and the body for the benchmark. Once the run is stopped, nothing more is sent."""
        if self.stopped is not None:
            return 403, _error(f"refused by the gate: the run was stopped. {self.stopped}")
        try:
            status, answer = self._pass_on(path, word, raw)
        except (Refused, openrouter.NotAllowed, CapReached) as refusal:
            self.stopped = self.stopped or f"{type(refusal).__name__}: {refusal}"
            return 403, _error(f"refused by the gate: {refusal}")
        except Exception as error:  # noqa: BLE001 - the benchmark must get an answer, or it waits
            return 500, _error(f"the gate failed: {type(error).__name__}")
        self._has_worked |= status == 200
        if status in FOR_ALL or (not self._has_worked and 400 <= status < 500 and status not in PASSING):
            self.stopped = self.stopped or answer["error"]["message"]
        return status, answer

    def _pass_on(self, path: str, word: str | None, raw: bytes) -> Answer:
        if not path.split("?")[0].rstrip("/").endswith("/chat/completions"):
            raise Refused(f"only chat completions pass, not {path}")
        if word != f"Bearer {self.word}":
            raise Refused("the request does not come from the benchmark of this run")
        try:
            body = loads(raw)
            model = self.models.get(body["model"])
        except (ValueError, KeyError, TypeError):
            raise Refused("the request names no model") from None
        if model is None:
            raise Refused(f"{body['model']!r} has no --cap in this run")
        if body.get("stream"):
            raise Refused("a stream is not translated")
        if model.route == "responses":
            return self._through_the_proxy(body, model)
        return self._through_openrouter({**body, **model.fixed}, model)

    def _through_openrouter(self, body: dict[str, Any], model: Model) -> Answer:
        key = os.environ["OPENROUTER_API_KEY"]
        data, held = openrouter.reserve(model.ledger, body)
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "benchmark"}
        status, answer = 502, _error("the provider gave no answer")
        try:
            with _direct.open(urllib.request.Request(self.openrouter_url, data, headers), timeout=600) as reply:
                status, answer = reply.status, openrouter.read_answer(model.ledger, held, reply.read())
        except urllib.error.HTTPError as error:
            status, answer = error.code, _error(f"the provider answered HTTP {error.code}{_said(error, key)}")
        except (OSError, ValueError):
            pass
        used = answer.get("usage") if status == 200 else None
        if isinstance(used, dict) and {"prompt_tokens", "completion_tokens"} <= set(used):
            tokens = SimpleNamespace(input_tokens=used["prompt_tokens"], output_tokens=used["completion_tokens"])
            model.ledger.settle(held, SimpleNamespace(usage=tokens))  # type: ignore[arg-type]
        else:  # it may have been billed all the same
            model.ledger.settle(held, None, f"HTTP {status}")
        if status == 200 and not (isinstance(answer, dict) and answer.get("choices")):
            return 502, _error(f"the provider answered without a message{_inside(answer, key)}")
        return status, answer

    def _through_the_proxy(self, body: dict[str, Any], model: Model) -> Answer:
        if self.responses_url is None:
            raise Refused("give --responses-url for a model of the local proxy")
        if body.get("tool_choice", "auto") != "auto":
            raise Refused(f"not translated: tool_choice {body['tool_choice']}")
        # The Responses API has no seed. The benchmark sends its own with every request; it still fixes the
        # customer and the pairs, and only the agent does not get it.
        if more := sorted(set(body) - {"model", "messages", "tools", "tool_choice", "seed"}):
            raise Refused(f"not translated for the Responses API: {more}. Give the benchmark no such option")
        try:
            done = ChatClient(model.ledger, self.responses_url).create(
                model=model.name,
                messages=[{"content": None, **message} for message in body["messages"]],
                tools=body.get("tools") or (),
                extra_body=dict(model.fixed) or None,
            )
        except ProviderError as error:
            return error.status_code or 502, _error(str(error))
        return 200, _as_json(done, model.name)


def _as_json(done: Any, model: str) -> dict[str, Any]:
    """A chat completion, from what the bridge returns."""
    message, ended = done.choices[0].message, done.choices[0].finish_reason
    calls = [
        {"id": call.id, "type": "function", "function": {"name": call.function.name, "arguments": call.function.arguments}}
        for call in message.tool_calls or ()
    ]
    said = {"role": "assistant", "content": message.content, **({"tool_calls": calls} if calls else {})}
    used = done.usage
    usage = {
        "prompt_tokens": used.prompt_tokens,
        "completion_tokens": used.completion_tokens,
        "total_tokens": (used.prompt_tokens or 0) + (used.completion_tokens or 0),
        "completion_tokens_details": {"reasoning_tokens": used.completion_tokens_details.reasoning_tokens},
    }
    # litellm knows no refusal. The text says it.
    choice = {"index": 0, "message": said, "finish_reason": "stop" if ended in (None, "refusal") else ended}
    return {
        "id": f"gate-{secrets.token_hex(8)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": done.model or model,
        "choices": [choice],
        "usage": usage,
    }


def _said(error: urllib.error.HTTPError, key: str) -> str:
    """The provider's own words without the key. After 401 and 403 they are left out: providers quote
    parts of the key there."""
    if error.code in (401, 403):
        return ""
    try:
        return f": {_hide(key, error.read(1 << 16).decode(errors='replace'))}"[:2000]
    except OSError:
        return ""


def _inside(answer: Any, key: str) -> str:
    """OpenRouter can answer 200 with the error of its provider inside."""
    said = answer.get("error") if isinstance(answer, dict) else None
    return f": {_hide(key, json.dumps(said))}"[:2000] if said else ""


def _error(message: str) -> dict[str, Any]:
    return {"error": {"message": message, "type": "gate"}}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the key would go with it


_direct = urllib.request.build_opener(_NoRedirect)


def serve(gate: Gate) -> ThreadingHTTPServer:
    """On a port of its own, for this machine only."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._send(*gate.answer(self.path, self.headers.get("Authorization"), raw))

        def do_GET(self) -> None:
            self._send(*gate.answer(self.path, self.headers.get("Authorization"), b""))

        def _send(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: Any) -> None:  # a request line could hold what a benchmark sends
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def without_keys(environ: Mapping[str, str], address: str, word: str) -> dict[str, str]:
    """The environment of the benchmark: no secret of ours, and every provider address is the gate."""
    child = {name: value for name, value in environ.items() if not any(part in name.upper() for part in SECRET)}
    child.update(dict.fromkeys(ADDRESSES, address))
    child.update(dict.fromkeys(KEYS, word))
    child["PYTHON_DOTENV_DISABLED"] = (
        "1"  # the benchmark reads .env files of the folders above it, which could hold a key
    )
    return child


def run(gate: Gate, command: Sequence[str]) -> int:
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    options.add_argument("--out", type=Path, required=True)
    parsed, _ = options.parse_known_args(command)
    folder = (parsed.out / "simulations").resolve()
    try:
        bind_run(folder, [model.ledger for model in gate.models.values()])
    except (CapReached, OSError, ValueError) as error:
        raise SystemExit(f"tau2: cannot resume with this budget: {error}") from error
    server = serve(gate)
    address = f"http://127.0.0.1:{server.server_address[1]}/v1"
    environment = without_keys(os.environ, address, gate.word)
    environment["PLOTARMOR_TAU2_RUNS"] = str(folder)
    child = subprocess.Popen(list(command), env=environment)
    try:
        while child.poll() is None and gate.stopped is None:
            time.sleep(0.2)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        server.shutdown()
        server.server_close()
    for model in gate.models.values():
        print(f"gate: {model.name}: ${model.ledger.spent:.4f} at list prices, over all runs of its ledger", file=sys.stderr)
    if gate.stopped is not None:
        print(f"gate: STOPPED, and what ran is not a result. {gate.stopped}", file=sys.stderr)
        return 3
    return int(child.returncode)


def models(file: Path, folder: Path, caps: Sequence[str]) -> dict[str, Model]:
    """The models of this run, by the name that the benchmark sends. `caps` are lines of `short=dollars`."""
    try:
        known = budget_object(file.read_text(encoding="utf-8"))
        pinned = budget_object(MODELS.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise SystemExit("gate: invalid model settings. Use the pinned models file.") from error
    folder.mkdir(parents=True, exist_ok=True)
    made = {}
    for line in caps:
        short, _, cap = line.partition("=")
        if short not in known or short == "about":
            raise SystemExit(f"gate: {short} is not in {file.name}")
        about = known[short]
        if short not in pinned or not same_settings(about, pinned[short]) or about["model"] in made:
            raise SystemExit("gate: use one cap per model and the pinned model settings")
        if about["route"] == "openrouter":
            try:
                openrouter.check(
                    OPENROUTER, {"model": about["model"], **about["fixed"]}, output_limit=about["max_output"]
                )
            except openrouter.NotAllowed as error:
                raise SystemExit(f"gate: {error}") from error
        try:
            limit = exact_price(cap)
        except ValueError as error:
            raise SystemExit(f"gate: invalid cap for {short}: {error}") from error
        ledger = Ledger(
            folder / f"{short}.jsonl",
            limit,
            about["price_in"],
            about["price_out"],
            about["max_output"],
            model=about["model"],
        )
        made[about["model"]] = Model(about["model"], about["route"], about.get("fixed") or {}, ledger)
    return made


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ledgers", type=Path, required=True, help="a folder for what was spent")
    parser.add_argument(
        "--cap",
        action="append",
        required=True,
        metavar="NAME=DOLLARS",
        help="a model of models.json for this run, and the most that it may cost",
    )
    parser.add_argument("--models", type=Path, default=MODELS)
    parser.add_argument("--responses-url", help="the local proxy, for a model that speaks only the Responses API")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="after --: the benchmark")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command of the benchmark after --")
    gate = Gate(models(args.models, args.ledgers, args.cap), args.responses_url)
    needed = {"OPENAI_API_KEY" if model.route == "responses" else "OPENROUTER_API_KEY" for model in gate.models.values()}
    if missing := sorted(name for name in needed if not os.environ.get(name)):
        parser.error(f"set {' and '.join(missing)}")
    return run(gate, command)


if __name__ == "__main__":
    sys.exit(main())
