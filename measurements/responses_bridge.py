"""Run somebody else's benchmark, unchanged, on a model that speaks only the OpenAI Responses API.

    OPENAI_API_KEY=... python -m measurements.responses_bridge --ledger spent.jsonl --cap-usd 5 \\
        --price-in 0.10 --price-out 0.50 --max-output 128000 -- repo/run.py --base-url http://127.0.0.1:18765/v1 ...

The benchmark believes that it uses `openai.OpenAI` and its chat API. PlotArmor's own client sends each
request as a stream with nothing stored. As in the chat API, the model does not get its reasoning of
earlier turns back. The output limit of the benchmark is not sent, because the server ignores it, so
each request sets aside what the longest answer would cost. A request that could pass the cap is not sent.
"""

from __future__ import annotations

import argparse
import json
import os
import runpy
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from plotarmor.models import HttpModel, ModelError, ModelResponse, ModelSettings


class CapReached(BaseException):
    """Not an Exception: the benchmark would take that for a passing failure and try again."""


class Ledger:
    """What was spent at list prices. A failed request may have been billed, so it counts in full."""

    def __init__(self, path: Path, cap_usd: float, price_in: float, price_out: float, max_output: int) -> None:
        self._path, self._cap, self._in, self._out, self._max = path, cap_usd, price_in, price_out, max_output
        self._lock, self._held = threading.Lock(), 0.0
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        self.spent = sum(json.loads(line)["usd"] for line in lines)

    def hold(self, request_bytes: int) -> float:
        # A token is at least one byte, so this is more than any request can cost.
        most = (request_bytes * self._in + self._max * self._out) / 1e6
        with self._lock:
            if self.spent + self._held + most > self._cap:
                raise CapReached(f"${self.spent:.2f} spent; the next request could pass the cap of ${self._cap:.2f}")
            self._held += most
        return most

    def settle(self, held: float, answer: ModelResponse | None, note: str = "") -> None:
        tokens = answer.usage if answer else None
        known = tokens is not None and tokens.input_tokens is not None and tokens.output_tokens is not None
        usd = (tokens.input_tokens * self._in + tokens.output_tokens * self._out) / 1e6 if known else held
        line = {"at": time.time(), "usd": usd, "known": known, "note": note}
        with self._lock:
            self._held -= held
            self.spent += usd
            with self._path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(line) + "\n")


class ProviderError(Exception):
    def __init__(self, error: ModelError) -> None:
        super().__init__(f"{error.kind}: {error}")
        self.status_code = error.status


class ChatClient:
    """The one method of `openai.OpenAI` that a tool-calling loop needs."""

    def __init__(self, ledger: Ledger, base_url: str, api_key: str = "", **_: Any) -> None:
        self._ledger, self._base_url = ledger, base_url
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(
        self,
        *,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] = (),
        tool_choice: str = "auto",
        extra_body: Mapping[str, Any] | None = None,
        **unknown: Any,
    ) -> SimpleNamespace:
        if unknown or tool_choice != "auto":
            raise TypeError(f"not translated: {sorted(unknown) or tool_choice}")
        reasoning = (extra_body or {}).get("reasoning")
        client = HttpModel(
            ModelSettings(
                "responses",
                model,
                base_url=self._base_url,
                key_env="OPENAI_API_KEY",
                timeout_s=180,
                total_s=900,
                retries=0,  # the loop of the benchmark tries again, and each attempt is settled here
                options={"reasoning": dict(reasoning)} if reasoning else {},
            )
        )
        asked, schemas = [_message(m) for m in messages], [_tool(t) for t in tools]
        held = self._ledger.hold(len(json.dumps([asked, schemas]).encode()))
        try:
            answer = client.complete(asked, schemas)
        except ModelError as exc:
            self._ledger.settle(held, None, exc.kind)
            raise ProviderError(exc) from None
        except BaseException:
            self._ledger.settle(held, None, "stopped")
            raise
        self._ledger.settle(held, answer)
        return _completion(answer)


def _message(message: Mapping[str, Any]) -> dict[str, Any]:
    if not message.get("tool_calls"):
        return {key: value for key, value in message.items() if key != "tool_calls"}
    calls = [
        {"id": c["id"], "name": c["function"]["name"], "arguments": c["function"]["arguments"]}
        for c in message["tool_calls"]
    ]
    return {**message, "tool_calls": calls}


def _tool(tool: Mapping[str, Any]) -> dict[str, Any]:
    function = tool["function"]
    return {"name": function["name"], "description": function["description"], "input_schema": function["parameters"]}


def _completion(answer: ModelResponse) -> SimpleNamespace:
    calls = [
        SimpleNamespace(
            id=call.id,
            type="function",
            function=SimpleNamespace(
                name=call.name,
                arguments=call.arguments if isinstance(call.arguments, str) else json.dumps(call.arguments, ensure_ascii=False),
            ),
        )
        for call in answer.tool_calls
    ]
    usage = SimpleNamespace(
        prompt_tokens=answer.usage.input_tokens,
        completion_tokens=answer.usage.output_tokens,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=answer.usage.reasoning_tokens),
    )
    message = SimpleNamespace(role="assistant", content=answer.text, tool_calls=calls or None)
    choice = SimpleNamespace(message=message, finish_reason=answer.finish_reason)
    return SimpleNamespace(id=None, model=answer.model_id, provider="Responses API", choices=[choice], usage=usage)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ledger", type=Path, required=True)
    for name in ("--cap-usd", "--price-in", "--price-out"):
        parser.add_argument(name, type=float, required=True)
    parser.add_argument("--max-output", type=int, required=True, help="the longest answer of the model, in tokens")
    parser.add_argument("script")
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    ledger = Ledger(args.ledger, args.cap_usd, args.price_in, args.price_out, args.max_output)

    import openai  # the benchmark's own dependency, not one of PlotArmor

    openai.OpenAI = lambda **given: ChatClient(ledger, **given)  # type: ignore[assignment,misc]
    sys.argv = [args.script, *args.arguments]
    sys.path.insert(0, os.path.dirname(os.path.abspath(args.script)))
    try:
        runpy.run_path(args.script, run_name="__main__")
    finally:
        print(f"spent at list prices, over all runs of this ledger: ${ledger.spent:.4f}", file=sys.stderr)


if __name__ == "__main__":
    main()
