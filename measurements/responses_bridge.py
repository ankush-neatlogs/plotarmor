"""Run somebody else's benchmark, unchanged, on a model that speaks only the OpenAI Responses API.

    OPENAI_API_KEY=... python -m measurements.responses_bridge --model gpt-6.3-astra --ledger spent.jsonl --run RUN_DIR --cap-usd 5 \\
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
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from plotarmor.models import HttpModel, ModelError, ModelResponse, ModelSettings
from plotarmor.models.responses import to_responses


class CapReached(BaseException):
    """Not an Exception: the benchmark would take that for a passing failure and try again."""


class KeyCameBack(CapReached):
    """A provider sent our key back. That is no answer of a model that we trust, so the run ends."""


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


def exact_price(text: str) -> float:
    """Reject numbers that would change value when stored by this ledger."""
    try:
        value = float(text)
        if math.isfinite(value) and value >= 0 and Decimal(text) == Decimal(str(value)):
            return value
    except (ValueError, InvalidOperation):
        pass
    raise ValueError("use a finite non-negative decimal that the ledger can represent exactly")


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate field in budget evidence")
    return record


def budget_object(text: str) -> dict[str, Any]:
    value = json.loads(text, parse_float=exact_price, parse_constant=exact_price, object_pairs_hook=_unique_fields)
    if not isinstance(value, dict):
        raise ValueError("the budget record must be a JSON object")
    return value


def same_settings(left: Any, right: Any) -> bool:
    # Python considers True equal to 1. The provider and the ledger require different JSON types.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _amount(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite non-negative number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return number


def _positive_amount(value: Any, name: str) -> float:
    number = _amount(value, name)
    if number <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return number


class Ledger:
    """What was spent at list prices, with durable reservations for requests in flight."""

    def __init__(
        self,
        path: Path,
        cap_usd: float,
        price_in: float,
        price_out: float,
        max_output: int,
        *,
        model: str,
        all_limit_usd: float | None = None,
        all_ledger_paths: Sequence[Path] = (),
        route: str | None = None,
    ) -> None:
        if not isinstance(model, str) or not model or model != model.strip():
            raise ValueError("give the exact model name")
        if isinstance(max_output, bool) or not isinstance(max_output, int) or max_output <= 0:
            raise ValueError("max_output must be a positive integer")
        self._path = path.resolve()
        self._cap = _positive_amount(cap_usd, "cap_usd")
        self._in = _positive_amount(price_in, "price_in")
        self._out = _positive_amount(price_out, "price_out")
        self._max = max_output
        self._input_price, self._output_price = Fraction(str(self._in)), Fraction(str(self._out))
        self._budget = {"model": model, "cap": self._cap, "in": self._in, "out": self._out, "max": self._max}
        self._route = route
        if route is not None:
            self._budget["route"] = route
        self._all_limit = None if all_limit_usd is None else _amount(all_limit_usd, "all_limit_usd")
        self._all_paths = tuple(item.resolve() for item in all_ledger_paths)
        if self._all_limit is not None and self._path not in self._all_paths:
            self._all_paths = (*self._all_paths, self._path)
        self._binding: _RunBudget | None = None
        self._lock = _lock_for(self._path)
        self._pending: dict[str, _Reservation] = {}
        self._stopped: str | None = None
        with self._locked() as file:
            spent, reserved, _ = self._state(file)
            self.spent = float(spent + reserved)

    @property
    def output_limit(self) -> int:
        return self._max

    def _all_used(self, current: Fraction) -> Fraction:
        if self._all_limit is None:
            return current
        used = current
        paths = self._all_paths
        if self._route is not None:
            paths = tuple(set(paths) | set(self._path.parent.glob("*.jsonl")))
        for path in paths:
            if path == self._path or path.name.startswith("rehearsal-") or not path.is_file():
                continue
            open_reservations: dict[str, Fraction] = {}
            with path.open(encoding="utf-8") as file:
                for number, line in enumerate(file, 1):
                    record = budget_object(line)
                    kind = record.get("kind")
                    if kind == "reserve":
                        budget = record.get("budget")
                        if not isinstance(budget, dict) or (
                            budget.get("route") != self._route if self._route is not None
                            else budget.get("model") != self._budget["model"]
                        ):
                            continue
                        reservation = record.get("reservation")
                        if not isinstance(reservation, str) or not reservation:
                            raise ValueError(f"invalid ledger reservation on line {number}")
                        open_reservations[reservation] = Fraction(str(_amount(record.get("usd"), "ledger usd")))
                    elif kind == "settle":
                        reservation = record.get("reservation")
                        if reservation in open_reservations:
                            used += Fraction(str(_amount(record.get("usd"), "ledger usd")))
                            del open_reservations[reservation]
                    elif kind is not None:
                        raise ValueError(f"invalid ledger record on line {number}")
            used += sum(open_reservations.values(), Fraction())
        return used

    def _check_all_limit(self, current: Fraction, most: float) -> None:
        if self._all_limit is not None and self._all_used(current) + Fraction(str(most)) > Fraction(str(self._all_limit)):
            raise CapReached(f"the model's all-run limit of ${self._all_limit:.2f} would be exceeded")

    def check_model(self, model: str) -> None:
        if model != self._budget["model"]:
            raise CapReached("the model does not match the reserved budget")

    @contextmanager
    def _route_locked(self) -> Iterator[None]:
        if self._route is None:
            yield
            return
        path = self._path.parent / f".plotarmor-{self._route}-budget.lock"
        with _lock_for(path), path.open("a") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(file, fcntl.LOCK_UN)

    @contextmanager
    def _locked(self) -> Iterator[Any]:
        with self._route_locked(), self._lock, self._path.open("a+", encoding="utf-8", newline="\n") as file:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX)
            try:
                if self._binding is not None:
                    self._binding.check()
                yield file
                if self._binding is not None:
                    self._binding.check()
            finally:
                file.flush()
                os.fsync(file.fileno())
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)

    def _state(self, file: Any, *, for_request: bool = False) -> tuple[Fraction, Fraction, dict[str, Fraction]]:
        spent = Fraction()
        held = Fraction()
        reservations: dict[str, Fraction] = {}
        issued: set[str] = set()
        file.seek(0)
        for number, line in enumerate(file, 1):
            if not line.endswith("\n"):
                raise ValueError(f"incomplete ledger record on line {number}")
            record = budget_object(line)
            _amount(record.get("at"), f"ledger timestamp on line {number}")
            if "note" in record and not isinstance(record["note"], str):
                raise ValueError(f"invalid ledger note on line {number}")
            usd = Fraction(str(_amount(record.get("usd"), f"ledger usd on line {number}")))
            kind = record.get("kind")
            if kind is None:
                if for_request:
                    raise CapReached("legacy debits have no reservation identity; reconcile before reuse")
                spent += usd
                continue
            reservation = record.get("reservation")
            if not isinstance(reservation, str) or not reservation or reservation != reservation.strip():
                raise ValueError(f"invalid ledger reservation on line {number}")
            if kind == "reserve" and reservation not in issued:
                if not same_settings(record.get("budget"), self._budget):
                    raise CapReached("the ledger belongs to a different or unknown budget")
                if usd != Fraction(str(self._cost(record.get("request_bytes"), self._max))):
                    raise ValueError(f"wrong reservation amount on line {number}")
                held += usd
                if spent + held > Fraction(str(self._cap)):
                    raise CapReached("a previous reservation exceeded the cap; reconcile before continuing")
                issued.add(reservation)
                reservations[reservation] = usd
            elif kind == "settle" and reservation in reservations:
                expected = reservations[reservation]
                if record.get("known") is True:
                    expected = Fraction(str(self._cost(record.get("input_tokens"), record.get("output_tokens"))))
                elif "input_tokens" in record or "output_tokens" in record:
                    raise ValueError(f"unknown settlement has token counts on line {number}")
                if not isinstance(record.get("known"), bool) or usd != expected:
                    raise ValueError(f"invalid ledger settlement on line {number}")
                if usd > reservations[reservation]:
                    raise CapReached("a previous charge exceeded its reservation; reconcile before continuing")
                spent += usd
                held -= reservations.pop(reservation)
            else:
                raise ValueError(f"invalid ledger record on line {number}")
        return spent, held, reservations

    @staticmethod
    def _append(file: Any, record: Mapping[str, Any]) -> None:
        file.seek(0, 2)
        file.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
        file.flush()
        os.fsync(file.fileno())

    def _cost(self, inputs: int, outputs: int) -> float:
        if type(inputs) is not int or inputs < 0 or type(outputs) is not int or outputs < 0:
            raise ValueError("invalid input or output count")
        exact = (inputs * self._input_price + outputs * self._output_price) / 1_000_000
        # A floating-point approximation must not lower a charge at the cap.
        amount = float(exact)
        return math.nextafter(amount, math.inf) if Fraction(str(amount)) < exact else amount

    def key_came_back(self, held: float, where: str) -> KeyCameBack:
        """Charge the request in full, note why, and hold nothing more: other threads must not go on asking."""
        self._stopped = f"the provider sent our API key back in {where}. Do not go on with it, and replace the key"
        self.settle(held, None, f"the key came back in {where}")
        return KeyCameBack(self._stopped)

    def hold(self, request_bytes: int) -> _Reservation:
        if self._stopped is not None:
            raise KeyCameBack(self._stopped)
        most = self._cost(request_bytes, self._max)
        with self._locked() as file:
            spent, reserved, _ = self._state(file, for_request=True)
            if spent + reserved + Fraction(str(most)) > Fraction(str(self._cap)):
                occupied = float(spent + reserved)
                raise CapReached(f"${occupied:.2f} spent; the next request could pass the cap of ${self._cap:.2f}")
            self._check_all_limit(spent + reserved, most)
            reservation = secrets.token_hex(16)
            self._append(
                file,
                {
                    "at": time.time(),
                    "kind": "reserve",
                    "reservation": reservation,
                    "usd": most,
                    "request_bytes": request_bytes,
                    "budget": self._budget,
                },
            )
            token = _Reservation(most, reservation)
            self._pending[reservation] = token
            self.spent = float(spent + reserved) + most
            return token

    def settle(self, held: float, answer: ModelResponse | None, note: str = "") -> None:
        with self._locked() as file:
            if not isinstance(held, _Reservation) or self._pending.get(held.reservation) is not held:
                raise ValueError("settle the original reservation with its owner")
            reservation = held.reservation
            reserved_amount = float(held)
            spent, reserved, reservations = self._state(file, for_request=True)
            if reservations.get(reservation) != Fraction(str(reserved_amount)):
                raise ValueError("reservation is not open in the ledger")
            usage = getattr(answer, "usage", None)
            inputs = getattr(usage, "input_tokens", None)
            outputs = getattr(usage, "output_tokens", None)
            try:
                usd = self._cost(inputs, outputs)
                known = True
            except (TypeError, ValueError, OverflowError):
                usd = reserved_amount
                known = False
            record = {
                "at": time.time(),
                "kind": "settle",
                "reservation": reservation,
                "usd": usd,
                "known": known,
                "note": str(note),
            }
            if known:
                record.update(input_tokens=inputs, output_tokens=outputs)
                thinking = getattr(usage, "reasoning_tokens", None)
                if type(thinking) is int and 0 <= thinking <= outputs:
                    record["thinking_tokens"] = thinking
            self._append(file, record)
            self._pending.pop(reservation, None)
            self.spent = float(spent + reserved - reservations[reservation]) + usd
            if usd > reserved_amount:
                raise CapReached("the charge exceeded its reservation; reconcile before continuing")


class _RunBudget:
    """The output owns the ledger choice. A ledger alone cannot detect a switch to an empty file."""

    def __init__(self, directory: Path, ledgers: Sequence[Ledger]) -> None:
        self.directory = directory.resolve()
        self.accounts = {str(item._path): item._budget for item in ledgers}
        if not ledgers or len(self.accounts) != len(ledgers):
            raise CapReached("give one ledger per model")

    def check(self, *, first: bool = False) -> None:
        marker = self.directory / ".plotarmor-budget.json"
        # Separate processes can start different arms at the same time. Only one sets the binding.
        with _lock_for(marker):
            folder = os.open(self.directory, os.O_RDONLY)
            try:
                fcntl.flock(folder, fcntl.LOCK_EX)
                current = {}
                for path, budget in self.accounts.items():
                    info = os.stat(path)
                    current[path] = [budget, info.st_dev, info.st_ino, info.st_size]
                if marker.exists():
                    saved = budget_object(marker.read_bytes().decode("utf-8"))
                    if same_settings(saved, current):
                        return
                    if saved.keys() != current.keys() or any(
                        not isinstance(saved[p], list)
                        or len(saved[p]) != 4
                        or not same_settings(saved[p][:3], state[:3])
                        or type(saved[p][3]) is not int
                        or not 0 <= saved[p][3] <= state[3]
                        for p, state in current.items()
                    ):
                        raise CapReached("the run budget changed; restore the original ledgers")
                elif not first or any(self.directory.iterdir()):
                    raise CapReached("saved output has no budget binding; do not resume it")
                with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as tmp:
                    json.dump(current, tmp, sort_keys=True, allow_nan=False)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, marker)
                os.fsync(folder)
            except (OSError, ValueError, TypeError, IndexError, AttributeError) as error:
                raise CapReached("cannot verify the saved budget; check the original ledgers") from error
            finally:
                os.close(folder)


def bind_run(directory: Path, ledgers: Sequence[Ledger]) -> None:
    """Before any agent starts, bind every arm of this run to the same set of ledger files."""
    directory.mkdir(parents=True, exist_ok=True)
    binding = _RunBudget(directory, ledgers)
    binding.check(first=True)
    for ledger in ledgers:
        ledger._binding = binding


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
        self._ledger.check_model(model)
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
        body = {"model": model, **to_responses(asked, schemas), **client.settings.options}
        held = self._ledger.hold(len(json.dumps(body).encode()))
        try:
            answer = client.complete(asked, schemas)
        except ModelError as exc:
            if client.key_came_back:
                raise self._ledger.key_came_back(held, "an error") from None
            self._ledger.settle(held, None, exc.kind)
            raise ProviderError(exc) from None
        except BaseException:
            self._ledger.settle(held, None, "stopped")
            raise
        if client.key_came_back:
            raise self._ledger.key_came_back(held, "an answer")
        if answer.model_id != model:
            self._ledger.settle(held, None, "wrong or missing response model")
            raise CapReached("the response does not confirm the requested model")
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
    parser.add_argument("--model", required=True, choices=["gpt-6.3-astra"])
    parser.add_argument("--ledger", type=Path, required=True)
    for name in ("--cap-usd", "--price-in", "--price-out"):
        parser.add_argument(name, type=exact_price, required=True)
    parser.add_argument("--max-output", type=int, required=True, help="the longest answer of the model, in tokens")
    parser.add_argument("--run", type=Path, required=True, help="the durable output directory for this benchmark run")
    parser.add_argument("script")
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    ledger = Ledger(args.ledger, args.cap_usd, args.price_in, args.price_out, args.max_output, model=args.model)
    try:
        bind_run(args.run or args.ledger.parent, [ledger])
    except (CapReached, OSError, ValueError) as error:
        raise SystemExit(f"responses bridge: cannot go on with this budget: {error}") from error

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
