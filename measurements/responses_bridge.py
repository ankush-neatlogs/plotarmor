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
import fcntl
import json
import math
import os
import runpy
import secrets
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from plotarmor.models import HttpModel, ModelError, ModelResponse, ModelSettings


class CapReached(BaseException):
    """Not an Exception: the benchmark would take that for a passing failure and try again."""


class _Reservation(float):
    def __new__(cls, amount: float, reservation: str) -> _Reservation:
        value = float.__new__(cls, amount)
        value.reservation = reservation
        return value


_path_locks: dict[Path, threading.RLock] = {}
_path_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    with _path_locks_guard:
        return _path_locks.setdefault(path, threading.RLock())


def _amount(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite non-negative number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return number


class Ledger:
    """What was spent at list prices, with durable reservations for requests in flight."""

    def __init__(self, path: Path, cap_usd: float, price_in: float, price_out: float, max_output: int) -> None:
        if isinstance(max_output, bool) or not isinstance(max_output, int) or max_output <= 0:
            raise ValueError("max_output must be a positive integer")
        self._path = path.resolve()
        self._cap = _amount(cap_usd, "cap_usd")
        self._in = _amount(price_in, "price_in")
        self._out = _amount(price_out, "price_out")
        self._max = max_output
        self._lock = _lock_for(self._path)
        self._pending: dict[str, _Reservation] = {}
        with self._locked() as file:
            spent, reserved, _ = self._state(file)
            self.spent = spent + reserved

    @contextmanager
    def _locked(self) -> Iterator[Any]:
        with self._lock, self._path.open("a+", encoding="utf-8") as file:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX)
            try:
                yield file
            finally:
                file.flush()
                os.fsync(file.fileno())
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)

    def _state(self, file: Any) -> tuple[float, float, dict[str, float]]:
        spent = 0.0
        reservations: dict[str, float] = {}
        file.seek(0)
        for number, line in enumerate(file.read().splitlines(), 1):
            try:
                record = json.loads(line)
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError(f"invalid ledger evidence on line {number}") from error
            if not isinstance(record, dict):
                raise ValueError(f"invalid ledger evidence on line {number}")
            kind = record.get("kind")
            if kind is None:
                spent += _amount(record.get("usd"), f"ledger usd on line {number}")
                if not math.isfinite(spent):
                    raise ValueError(f"invalid ledger total on line {number}")
                continue
            if kind == "reserve":
                reservation = record.get("reservation")
                if not isinstance(reservation, str) or not reservation or reservation in reservations:
                    raise ValueError(f"invalid ledger reservation on line {number}")
                reservations[reservation] = _amount(record.get("usd"), f"ledger usd on line {number}")
                continue
            if kind == "settle":
                reservation = record.get("reservation")
                if not isinstance(reservation, str) or reservation not in reservations:
                    raise ValueError(f"invalid ledger settlement on line {number}")
                if "known" in record and not isinstance(record["known"], bool):
                    raise ValueError(f"invalid ledger settlement on line {number}")
                spent += _amount(record.get("usd"), f"ledger usd on line {number}")
                if not math.isfinite(spent):
                    raise ValueError(f"invalid ledger total on line {number}")
                del reservations[reservation]
                continue
            raise ValueError(f"invalid ledger record on line {number}")
        reserved = 0.0
        for amount in reservations.values():
            reserved += amount
            if not math.isfinite(reserved):
                raise ValueError("invalid ledger reservations total")
        return spent, reserved, reservations

    @staticmethod
    def _append(file: Any, record: Mapping[str, Any]) -> None:
        file.seek(0, 2)
        file.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
        file.flush()
        os.fsync(file.fileno())

    def hold(self, request_bytes: int) -> _Reservation:
        if isinstance(request_bytes, bool) or not isinstance(request_bytes, int) or request_bytes < 0:
            raise ValueError("request_bytes must be a non-negative integer")
        try:
            most = (request_bytes * self._in + self._max * self._out) / 1e6
        except (OverflowError, ValueError) as error:
            raise ValueError("request cost is not finite") from error
        if not math.isfinite(most):
            raise ValueError("request cost is not finite")
        with self._locked() as file:
            spent, reserved, _ = self._state(file)
            if spent + reserved + most > self._cap:
                occupied = spent + reserved
                raise CapReached(f"${occupied:.2f} spent; the next request could pass the cap of ${self._cap:.2f}")
            reservation = secrets.token_hex(16)
            self._append(file, {"at": time.time(), "kind": "reserve", "reservation": reservation, "usd": most})
            token = _Reservation(most, reservation)
            self._pending[reservation] = token
            self.spent = spent + reserved + most
            return token

    def settle(self, held: float, answer: ModelResponse | None, note: str = "") -> None:
        if isinstance(held, _Reservation):
            reservation = held.reservation
            reserved_amount = float(held)
        else:
            reserved_amount = _amount(held, "held")
            matches = [token for token in self._pending.values() if float(token) == reserved_amount]
            if len(matches) != 1:
                raise ValueError("held must be a reservation returned by hold")
            reservation = matches[0].reservation
        with self._locked() as file:
            spent, reserved, reservations = self._state(file)
            if reservation not in reservations or reservations[reservation] != reserved_amount:
                raise ValueError("reservation is not open in the ledger")
            known = False
            usd = reserved_amount
            try:
                usage = answer.usage if answer is not None else None
                input_tokens = usage.input_tokens if usage is not None else None
                output_tokens = usage.output_tokens if usage is not None else None
                valid = (
                    isinstance(input_tokens, int)
                    and not isinstance(input_tokens, bool)
                    and input_tokens >= 0
                    and isinstance(output_tokens, int)
                    and not isinstance(output_tokens, bool)
                    and output_tokens >= 0
                )
                if valid:
                    measured = (input_tokens * self._in + output_tokens * self._out) / 1e6
                    if math.isfinite(measured):
                        known = True
                        usd = max(reserved_amount, measured)
            except (AttributeError, TypeError, ValueError, OverflowError):
                pass
            record = {
                "at": time.time(),
                "kind": "settle",
                "reservation": reservation,
                "usd": usd,
                "known": known,
                "note": str(note),
            }
            self._append(file, record)
            self._pending.pop(reservation, None)
            self.spent = spent + usd + reserved - reserved_amount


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
