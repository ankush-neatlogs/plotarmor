"""Shared in-memory state, ledger, controlled clock, and stable JSON helpers for tool packs."""

from __future__ import annotations

import copy
import functools
import inspect
import threading
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from plotarmor.contract import Effect
from plotarmor.interfaces import FoundEffect, error_code
from plotarmor.schema import ErrorInfo, SandboxCall

F = TypeVar("F", bound=Callable[..., Any])
_NO_SIMULATION = object()


def stable_json(value: Any) -> Any:
    """Return a deep copy with object keys in a stable order."""
    if isinstance(value, Mapping):
        return {key: stable_json(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [stable_json(item) for item in value]
    return copy.deepcopy(value)


def object_schema(
    properties: dict[str, Any],
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def tool_call(function: F) -> F:
    """Log one tool call, its result or error, and whether it changed the ledger."""
    signature = inspect.signature(function)

    @functools.wraps(function)
    def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(self, *args, **kwargs)
        arguments = {
            name: stable_json(value)
            for name, value in bound.arguments.items()
            if name != "self"
        }
        return self._run_tool(
            function.__name__,
            arguments,
            lambda: function(self, *args, **kwargs),
        )

    return wrapped  # type: ignore[return-value]


class Pack:
    """Base of the fake systems. Subclasses define their own domain state under one lock."""

    name = "pack"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
    ) -> None:
        self._lock = threading.RLock()
        self._simulation: dict[str, Any] = {}
        if isinstance(state, Mapping):
            simulation = state.get("simulation", {})
            if simulation is not None and not isinstance(simulation, Mapping):
                raise ValueError("simulation must be an object")
            self._simulation = stable_json(simulation or {})
        if state is not None and isinstance(state, Mapping) and "pack" in state:
            self._restore_snapshot(state)
            return
        if isinstance(visibility_delay_ms, bool) or not isinstance(visibility_delay_ms, int):
            raise ValueError("visibility_delay_ms must be a whole number")
        if visibility_delay_ms < 0:
            raise ValueError("visibility_delay_ms must be zero or more")
        self._clock_ms = 0
        self._visibility_delay_ms = visibility_delay_ms
        self._ledger: list[dict[str, Any]] = []
        self._next_order = 1
        self._calls: list[SandboxCall] = []
        self._current_call_number: int | None = None
        self._load(copy.deepcopy(dict(state)) if state is not None else None)

    def _restore_snapshot(self, state: Mapping[str, Any]) -> None:
        snapshot = stable_json(state)
        if snapshot.get("pack") != self.name:
            raise ValueError(f"snapshot is for pack {snapshot.get('pack')!r}, not {self.name!r}")
        clock_ms = snapshot.get("clock_ms")
        delay_ms = snapshot.get("visibility_delay_ms")
        ledger = snapshot.get("ledger", [])
        next_order = snapshot.get("next_order", 1)
        raw_calls = snapshot.get("calls", [])
        if (
            isinstance(clock_ms, bool)
            or not isinstance(clock_ms, int)
            or clock_ms < 0
            or isinstance(delay_ms, bool)
            or not isinstance(delay_ms, int)
            or delay_ms < 0
            or not isinstance(ledger, list)
            or not isinstance(raw_calls, list)
            or isinstance(next_order, bool)
            or not isinstance(next_order, int)
            or next_order < 1
        ):
            raise ValueError("snapshot has invalid clock, delay, ledger, calls or order counter")
        self._clock_ms = clock_ms
        self._visibility_delay_ms = delay_ms
        self._ledger = ledger
        self._next_order = next_order
        self._calls = [SandboxCall.from_dict(stable_json(call)) for call in raw_calls]
        self._current_call_number = None
        self._simulation = stable_json(snapshot.get("simulation", {}))
        if not isinstance(self._simulation, dict):
            raise ValueError("snapshot simulation must be an object")
        self._load(snapshot)

    def reset(self, state: Any = None) -> None:
        """Forget runs and logs, then start from `state` in the form of `state()`."""
        with self._lock:
            if state is not None and isinstance(state, Mapping) and "pack" in state:
                self._restore_snapshot(state)
                return
            self._clock_ms = 0
            self._ledger = []
            self._next_order = 1
            self._calls = []
            self._current_call_number = None
            self._simulation = stable_json((state or {}).get("simulation", {})) if isinstance(state, Mapping) else {}
            if not isinstance(self._simulation, dict):
                raise ValueError("simulation must be an object")
            self._load(copy.deepcopy(dict(state)) if state is not None else None)

    @property
    def ledger(self) -> list[dict[str, Any]]:
        """Every effect that happened, in the order it happened."""
        with self._lock:
            return stable_json(self._ledger)

    @property
    def now_ms(self) -> int:
        with self._lock:
            return self._clock_ms

    @property
    def visibility_delay_ms(self) -> int:
        return self._visibility_delay_ms

    def calls(self) -> tuple[SandboxCall, ...]:
        """Every call to every tool, in order, with arguments, result or error."""
        with self._lock:
            return tuple(SandboxCall.from_dict(call.to_dict()) for call in self._calls)

    def effects(self) -> tuple[Effect, ...]:
        """One effect for each record that a call created or changed since reset."""
        with self._lock:
            return tuple(
                Effect(
                    id=entry["id"],
                    tool=entry["tool"],
                    call_id=entry.get("call_id"),
                    idempotency_key=entry.get("idempotency_key"),
                    fields=stable_json(entry["fields"]),
                )
                for entry in self._ledger
            )

    def state(self) -> dict[str, list[dict[str, Any]]]:
        """A copy of all records by collection, each record with an id."""
        raise NotImplementedError

    def advance(self, ms: int) -> None:
        """Move the controlled clock forward."""
        if isinstance(ms, bool) or not isinstance(ms, int) or ms < 0:
            raise ValueError("ms must be a whole number that is zero or more")
        with self._lock:
            self._clock_ms += ms

    def snapshot(self) -> dict[str, Any]:
        """Return the full state as JSON in a stable order."""
        with self._lock:
            document = {
                "pack": self.name,
                "clock_ms": self._clock_ms,
                "visibility_delay_ms": self._visibility_delay_ms,
                "next_order": self._next_order,
                "simulation": self._simulation,
                **self._state(),
                "ledger": self._ledger,
                "calls": [call.to_dict() for call in self._calls],
            }
            return stable_json(document)

    def _run_tool(self, name: str, arguments: dict[str, Any], call: Callable[[], Any]) -> Any:
        with self._lock:
            number = len(self._calls) + 1
            previous = self._current_call_number
            self._current_call_number = number
            before = len(self._ledger)
            try:
                try:
                    simulated = self._simulated_result(name, number)
                    result = call() if simulated is _NO_SIMULATION else simulated
                except BaseException as error:
                    wrote = len(self._ledger) > before
                    info = ErrorInfo(
                        code=error_code(error) or type(error).__name__,
                        message=str(error),
                    )
                    self._calls.append(
                        SandboxCall(
                            number=number,
                            tool=name,
                            arguments=arguments,
                            at_ms=self._clock_ms,
                            wrote=wrote,
                            result=None,
                            error=info,
                        )
                    )
                    raise
                wrote = len(self._ledger) > before
                self._calls.append(
                    SandboxCall(
                        number=number,
                        tool=name,
                        arguments=arguments,
                        at_ms=self._clock_ms,
                        wrote=wrote,
                        result=result,
                        error=None,
                    )
                )
                return result
            finally:
                self._current_call_number = previous

    def _simulated_result(self, name: str, number: int) -> Any:
        """Apply deterministic fixture behavior without changing the fault vocabulary."""
        for setting in ("embedded_errors", "wrong_results", "stale_results"):
            values = self._simulation.get(setting, {})
            if not isinstance(values, Mapping) or name not in values:
                continue
            value = values[name]
            if isinstance(value, list):
                value = value[min(number - 1, len(value) - 1)] if value else _NO_SIMULATION
            if setting == "embedded_errors" and value is not _NO_SIMULATION:
                value = value if isinstance(value, Mapping) else {"error": value}
            return stable_json(value)
        queues = self._simulation.get("queues", {})
        if isinstance(queues, Mapping) and name in queues:
            setting = queues[name]
            if not isinstance(setting, Mapping):
                setting = {}
            return stable_json(
                setting.get(
                    "result",
                    {
                        "accepted": True,
                        "job_id": setting.get("job_id", f"job-{number}"),
                        "status": setting.get("status", "queued"),
                    },
                )
            )
        return _NO_SIMULATION

    def _load(self, state: Mapping[str, Any] | None) -> None:
        raise NotImplementedError

    def _state(self) -> dict[str, Any]:
        raise NotImplementedError

    def _record(
        self,
        effect_id: str,
        tool: str,
        fields: Mapping[str, Any],
        result: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> None:
        """Append one ledger entry. The caller holds the lock."""
        self._ledger.append(
            {
                "id": effect_id,
                "tool": tool,
                "order": self._next_order,
                "fields": stable_json(fields),
                "result": stable_json(result),
                "visible_at_ms": self._clock_ms + self._visibility_delay_ms,
                "idempotency_key": idempotency_key,
                "call_id": None if self._current_call_number is None else str(self._current_call_number),
            }
        )
        self._next_order += 1

    def _effects(
        self,
        tool: str,
        identity: Mapping[str, Any] | None = None,
    ) -> tuple[FoundEffect, ...]:
        """Return visible ledger effects for a tool, filtered by identity fields."""
        with self._lock:
            found = []
            for entry in self._ledger:
                if entry["tool"] != tool:
                    continue
                if entry["visible_at_ms"] > self._clock_ms:
                    continue
                if identity is not None and any(
                    entry["fields"].get(key) != value for key, value in identity.items()
                ):
                    continue
                found.append(
                    FoundEffect(
                        effect_id=entry["id"],
                        fields=stable_json(entry["fields"]),
                        result=stable_json(entry["result"]),
                    )
                )
            return tuple(found)
