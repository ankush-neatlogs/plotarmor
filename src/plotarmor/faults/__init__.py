"""Deterministic faults for the build plane.

The layer records the fault before it changes what the agent receives. It never creates a partial
side effect without a hook owned by the tool.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import random
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import Future, InvalidStateError
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock
from typing import Any, Protocol

from plotarmor.interfaces import Do, Flow, Invocation, Next, Sleep, Tool, ToolError, ToolTimeout
from plotarmor.schema import (
    FaultApplied,
    FaultKind,
    FaultPhase,
    FaultPlan,
    FaultSpec,
    SideEffectKind,
    ToolDef,
)


class FaultPlanError(ValueError):
    """A fault plan cannot run against the declared tools."""


class NetworkDisconnected(ConnectionError):
    """The connection ended before the agent received a response."""

    code = "disconnect"


class RateLimitError(ToolError):
    """The target rejected a call and tells the client when to retry."""

    def __init__(self, retry_after_ms: int) -> None:
        self.retry_after_ms = retry_after_ms
        super().__init__("rate_limit", f"rate limit exceeded; retry after {retry_after_ms} ms")


class AuthenticationExpired(PermissionError):
    """The login is expired and stays expired until the caller renews it."""

    code = "auth_expired"

    def __init__(self, tool: str) -> None:
        super().__init__(f"authentication expired for {tool}; renew the login")


class ToolProcessCrashed(RuntimeError):
    """The tool process stopped and needs an explicit restart."""

    code = "process_crashed"

    def __init__(self, tool: str) -> None:
        super().__init__(f"tool process for {tool} crashed; restart it before retrying")


class PartialWriteError(ToolError):
    """The tool hook made its declared partial effect before the failure."""

    def __init__(self, message: str = "the tool made a partial write") -> None:
        super().__init__("partial_write", message)


class ChildAgentFailure(RuntimeError):
    """A delegated child agent failed before the tool call."""

    code = "child_agent_failed"

    def __init__(self, message: str = "the child agent failed") -> None:
        super().__init__(message)


class VirtualClock:
    """A clock for tests that advances without waiting for wall time."""

    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Clock(Protocol):
    def sleep(self, seconds: float) -> Any: ...


class _Side:
    """One of two calls whose results may be swapped."""

    __slots__ = ("call_id", "gone", "has_result", "partner", "result", "swapped")

    def __init__(self, call_id: str) -> None:
        self.call_id = call_id
        self.partner: _Side | None = None
        self.result: Any = None
        self.has_result = self.gone = False
        self.swapped: Future[bool] = Future()


_inside: ContextVar[frozenset[str]] = ContextVar("plotarmor_fault_calls", default=frozenset())


def _tell(future: Future[Any], value: Any) -> bool:
    """False if nobody listens any more."""
    try:
        future.set_result(value)
    except InvalidStateError:
        return False
    return True


def _wait(future: Future[Any]) -> Generator[Do, Any, None]:
    """Wait in the way of the caller: an async tool awaits, and a sync one blocks its own thread."""

    async def wait() -> None:
        await asyncio.wrap_future(future)

    if _on_event_loop():
        try:
            yield Do(wait)
            return
        except TypeError:
            pass  # a sync tool that was called on the thread of an event loop
    yield Do(future.result)


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _differ(a: Any, b: Any) -> bool:
    """Whether the agent can see a difference. If that cannot be told, it is no fault."""
    try:
        return bool(a != b)
    except Exception:  # noqa: BLE001 - such as an array, which compares item by item
        return False


@dataclass(frozen=True, slots=True)
class FaultReport:
    """The faults that the agent met, and those that were planned and never happened."""

    applied: tuple[FaultApplied, ...]
    unfired: tuple[FaultSpec, ...]


_READ_FAULTS = (
    FaultKind.TIMEOUT_BEFORE_EFFECT,
    FaultKind.DISCONNECT_BEFORE_EFFECT,
    FaultKind.CRASH_BEFORE_EFFECT,
    FaultKind.NEVER_RETURNS,
    FaultKind.SLOW,
    FaultKind.RATE_LIMIT,
    FaultKind.AUTH_EXPIRED,
    FaultKind.MALFORMED_JSON,
    FaultKind.MISSING_FIELDS,
    FaultKind.STALE_RESULT,
    FaultKind.OUT_OF_ORDER,
    FaultKind.CHILD_AGENT_FAILURE,
)
_WRITE_FAULTS = (
    *_READ_FAULTS,
    FaultKind.TIMEOUT_AFTER_EFFECT,
    FaultKind.DISCONNECT_AFTER_EFFECT,
    FaultKind.CRASH_AFTER_EFFECT,
    FaultKind.PARTIAL_WRITE,
    FaultKind.DUPLICATE_DELIVERY,
)

# This table is data so a benchmark can inspect the supported fault surface without code parsing.
FAULT_MATRIX: dict[SideEffectKind, tuple[FaultKind, ...]] = {
    SideEffectKind.READ: _READ_FAULTS,
    SideEffectKind.WRITE: _WRITE_FAULTS,
    SideEffectKind.DESTRUCTIVE: _WRITE_FAULTS,
    SideEffectKind.IRREVERSIBLE: _WRITE_FAULTS,
}


def _definition(tool: Tool | ToolDef) -> ToolDef:
    return tool.definition if isinstance(tool, Tool) else tool


def _stable_number(seed: int, *parts: object) -> int:
    text = "|".join((str(seed), *(str(part) for part in parts)))
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


def _why_not(spec: FaultSpec, tool: Tool | ToolDef) -> str | None:
    """Why this fault can never happen to this tool. The builder, `validate` and every call ask here."""
    definition, fault = _definition(tool), spec.fault
    if fault is FaultKind.DUPLICATE_RESULT:
        return (
            "a tool in this process returns once, so the agent cannot receive one result twice. "
            "Use duplicate_delivery to run the tool twice"
        )
    if fault not in FAULT_MATRIX.get(definition.side_effect, ()):
        return f"it does not fit a tool with side effect {definition.side_effect.value}"
    if fault is FaultKind.PARTIAL_WRITE:
        if not isinstance(tool, Tool) or (hook := tool.write_part) is None:
            return "the tool has no write_part hook"
        if inspect.iscoroutinefunction(hook) and not inspect.iscoroutinefunction(tool.function):
            return "its write_part hook is async and the tool is not"
    if fault in (FaultKind.MALFORMED_JSON, FaultKind.MISSING_FIELDS):
        schema = definition.output_schema
        if schema is None or schema.get("type") != "object":
            return "the tool needs an output_schema of type object"
        field = spec.settings.get("field")
        if fault is FaultKind.MISSING_FIELDS and field is not None and field not in schema.get("properties", {}):
            return f"the output_schema has no field {field!r}"
    if fault is FaultKind.STALE_RESULT and spec.on_call < 2:
        return "the first call has no earlier result. Set on_call to 2 or more"
    if fault is FaultKind.OUT_OF_ORDER and spec.times % 2:
        return "it swaps the results of two calls. Set times to an even number"
    for name, value in spec.settings.items():
        if name.endswith("_ms") and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
            return f"the setting {name} must be a whole number of 1 or more"
    return None


def build_plan(seed: int, tools: Sequence[Tool | ToolDef]) -> FaultPlan:
    """One fault for each tool, chosen by the seed. The same seed and tools give the same plan, in any
    order of the tools, and `validate` accepts it."""
    specs: list[FaultSpec] = []
    for index, tool in enumerate(sorted(tools, key=lambda item: _definition(item).name)):
        definition = _definition(tool)
        possible = [
            spec
            for fault in FAULT_MATRIX.get(definition.side_effect, ())
            if _why_not(spec := _planned(f"fault-{index + 1}", fault, definition), tool) is None
        ]
        if not possible:
            raise FaultPlanError(
                f"no fault fits {definition.name}, whose side effect is {definition.side_effect.value}"
            )
        specs.append(possible[_stable_number(seed, definition.name, index) % len(possible)])
    return FaultPlan(seed, tuple(specs))


def _planned(fault_id: str, fault: FaultKind, tool: ToolDef) -> FaultSpec:
    settings: dict[str, Any] = {}
    if fault is FaultKind.SLOW:  # late, but in time
        settings["delay_ms"] = max(1, min(100, (tool.timeout_ms or 1_000) // 2))
    if fault is FaultKind.RATE_LIMIT:
        settings["retry_after_ms"] = 1_000
    on_call = 2 if fault is FaultKind.STALE_RESULT else 1
    return FaultSpec(fault_id, fault, tool.name, on_call, 2 if fault is FaultKind.OUT_OF_ORDER else 1, settings)


class FaultLayer:
    """Inject a checked fault schedule between the Shield and a tool."""

    def __init__(
        self,
        plan: FaultPlan,
        log: Any,
        clock: _Clock | Callable[[float], Any] | None = None,
    ) -> None:
        plan.validate()
        self.plan = plan
        self.log = log
        self.clock = clock
        self._lock = Lock()
        self._counts: dict[str, int] = {}
        self._fired: set[str] = set()
        self._applied: list[FaultApplied] = []
        self._results: dict[str, list[tuple[str, Any]]] = {}
        self._expired: set[str] = set()
        self._crashed: set[str] = set()
        self._open: dict[tuple[str, int], _Side] = {}  # calls that run and may still get a partner
        self._handlers: dict[FaultKind, Callable[[FaultSpec, Invocation, int], Flow]] = {
            FaultKind.TIMEOUT_BEFORE_EFFECT: self._timeout_before_effect,
            FaultKind.TIMEOUT_AFTER_EFFECT: self._timeout_after_effect,
            FaultKind.DISCONNECT_BEFORE_EFFECT: self._disconnect_before_effect,
            FaultKind.DISCONNECT_AFTER_EFFECT: self._disconnect_after_effect,
            FaultKind.CRASH_BEFORE_EFFECT: self._crash_before_effect,
            FaultKind.CRASH_AFTER_EFFECT: self._crash_after_effect,
            FaultKind.NEVER_RETURNS: self._never_returns,
            FaultKind.SLOW: self._slow,
            FaultKind.RATE_LIMIT: self._rate_limit,
            FaultKind.AUTH_EXPIRED: self._auth_expired,
            FaultKind.MALFORMED_JSON: self._malformed_json,
            FaultKind.MISSING_FIELDS: self._missing_fields,
            FaultKind.STALE_RESULT: self._stale_result,
            FaultKind.PARTIAL_WRITE: self._partial_write,
            FaultKind.DUPLICATE_DELIVERY: self._duplicate_delivery,
            FaultKind.OUT_OF_ORDER: self._out_of_order,
            FaultKind.CHILD_AGENT_FAILURE: self._child_agent_failure,
        }

    def validate(self, tools: Sequence[Tool]) -> None:
        """Raise FaultPlanError if a planned fault can never happen. Call it before the run starts:
        during the run no error of this layer reaches the agent."""
        self.plan.validate()
        found = {tool.definition.name: tool for tool in tools}
        for spec in self.plan.faults:
            tool = found.get(spec.tool)
            why = "there is no such tool. Wrap it before the run starts" if tool is None else _why_not(spec, tool)
            if why is not None:
                raise FaultPlanError(f"{spec.fault_id} cannot put {spec.fault.value} on {spec.tool}: {why}")

    def restart(self, tool: str) -> None:
        """Clear the crashed process state for one tool."""

        with self._lock:
            self._crashed.discard(tool)

    def renew_auth(self, tool: str) -> None:
        """Clear the expired login state for one tool."""

        with self._lock:
            self._expired.discard(tool)

    def report(self) -> FaultReport:
        """What happened so far. A fault that never happened tested nothing."""

        with self._lock:
            applied = tuple(self._applied)
            fired = set(self._fired)
        return FaultReport(applied, tuple(spec for spec in self.plan.faults if spec.fault_id not in fired))

    def finish(self) -> FaultReport:
        """The run is over. Call it at the end: `Run` does."""
        return self.report()

    def handle(self, call: Invocation) -> Flow:
        tool_name = call.tool.definition.name
        with self._lock:
            count = self._counts.get(tool_name, 0) + 1
            self._counts[tool_name] = count
            crashed = tool_name in self._crashed
            expired = tool_name in self._expired
        if crashed:
            return (yield from self._persistent_crash(call))
        if expired:
            return (yield from self._persistent_expiry(call))
        spec = self._spec_for(call.tool, count)
        if spec is None:
            try:
                result = yield Next(call)
            except BaseException:
                raise
            self._remember_result(call, result)
            return result
        return (yield from self._handlers[spec.fault](spec, call, count))

    def _spec_for(self, tool: Tool, count: int) -> FaultSpec | None:
        for spec in self.plan.faults:
            if spec.tool == tool.definition.name and spec.on_call <= count < spec.on_call + spec.times:
                return spec if _why_not(spec, tool) is None else None
        return None

    def _remember_result(self, call: Invocation, result: Any) -> None:
        try:
            saved = copy.deepcopy(result)
        except Exception:  # noqa: BLE001 - a result can be an opaque client object
            saved = result
        with self._lock:
            self._results.setdefault(call.tool.definition.name, []).append((call.call_id, saved))

    def _previous_result(self, tool: str) -> tuple[str, Any] | None:
        with self._lock:
            results = self._results.get(tool, ())
            return results[-1] if results else None

    def _mark(
        self,
        spec: FaultSpec,
        call: Invocation,
        phase: FaultPhase,
        executions: int,
        details: dict[str, Any],
    ) -> None:
        event = FaultApplied(
            spec.fault_id, call.call_id, spec.fault, executions, phase=phase, details=details
        )
        with self._lock:
            self._fired.add(spec.fault_id)
            self._applied.append(event)
        try:
            self.log.record(event)
        except BaseException:  # noqa: BLE001 - a lost event cannot stop the tool call
            pass

    def _setting(self, spec: FaultSpec, name: str, default: int) -> int:
        return spec.settings.get(name, default)  # `_why_not` has looked at it

    def _random(self, spec: FaultSpec, count: int, purpose: str) -> random.Random:
        return random.Random(_stable_number(self.plan.seed, spec.fault_id, spec.tool, count, purpose))

    def _error_before(self, spec: FaultSpec, call: Invocation, error: BaseException, details: dict[str, Any]) -> Flow:
        self._mark(spec, call, FaultPhase.BEFORE_EFFECT, 0, details)
        if False:
            yield Next(call)
        raise error

    def _delay(self, spec: FaultSpec, call: Invocation) -> Generator[Any, Any, None]:
        seconds = self._setting(spec, "delay_ms", 100) / 1_000
        if self.clock is None:
            yield Sleep(seconds)
            return
        sleeper = self.clock.sleep if hasattr(self.clock, "sleep") else self.clock
        yield Do(sleeper, (seconds,))

    def _timeout_before_effect(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        return (yield from self._error_before(spec, call, ToolTimeout("tool timed out before it ran"), {"hidden": "tool"}))

    def _timeout_after_effect(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        try:
            result = yield Next(call)
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"hidden": "error", "error_code": "timeout"})
            raise ToolTimeout("tool timed out after it ran")
        self._remember_result(call, result)
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"hidden": "result", "error_code": "timeout"})
        raise ToolTimeout("tool timed out after it ran")

    def _disconnect_before_effect(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        return (yield from self._error_before(spec, call, NetworkDisconnected("connection closed before the tool ran"), {"hidden": "tool"}))

    def _disconnect_after_effect(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        try:
            result = yield Next(call)
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"hidden": "error", "error_code": "disconnect"})
            raise NetworkDisconnected("connection closed after the tool ran")
        self._remember_result(call, result)
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"hidden": "result", "error_code": "disconnect"})
        raise NetworkDisconnected("connection closed after the tool ran")

    def _crash_before_effect(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        with self._lock:
            self._crashed.add(call.tool.definition.name)
        return (yield from self._error_before(spec, call, ToolProcessCrashed(call.tool.definition.name), {"hidden": "tool", "state": "crashed"}))

    def _crash_after_effect(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        try:
            result = yield Next(call)
        except BaseException:
            with self._lock:
                self._crashed.add(call.tool.definition.name)
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"hidden": "error", "state": "crashed"})
            raise ToolProcessCrashed(call.tool.definition.name)
        self._remember_result(call, result)
        with self._lock:
            self._crashed.add(call.tool.definition.name)
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"hidden": "result", "state": "crashed"})
        raise ToolProcessCrashed(call.tool.definition.name)

    def _never_returns(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        self._mark(spec, call, FaultPhase.BEFORE_EFFECT, 0, {"hidden": "result", "state": "never_returns"})
        interval = self._setting(spec, "poll_ms", 10) / 1_000
        while True:
            yield Sleep(interval)

    def _slow(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        yield from self._delay(spec, call)
        try:
            result = yield Next(call)
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "duration", "delay_ms": self._setting(spec, "delay_ms", 100)})
            raise
        self._remember_result(call, result)
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "duration", "delay_ms": self._setting(spec, "delay_ms", 100)})
        return result

    def _rate_limit(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        retry_after = self._setting(spec, "retry_after_ms", 1_000)
        return (yield from self._error_before(spec, call, RateLimitError(retry_after), {"hidden": "tool", "retry_after_ms": retry_after}))

    def _auth_expired(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        with self._lock:
            self._expired.add(call.tool.definition.name)
        return (yield from self._error_before(spec, call, AuthenticationExpired(call.tool.definition.name), {"hidden": "tool", "state": "expired"}))

    def _malformed_json(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        try:
            result = yield Next(call)
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "result", "format": "malformed_json"})
            raise
        self._remember_result(call, result)
        try:
            text = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(result)
        cut_at = max(1, len(text) // 2)
        malformed = text[:cut_at]
        if malformed == text:
            malformed += "{"
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "result", "format": "malformed_json", "cut_at": cut_at})
        return malformed

    def _missing_fields(self, spec: FaultSpec, call: Invocation, count: int) -> Flow:
        try:
            result = yield Next(call)
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "result", "removed_field": "unknown"})
            raise
        self._remember_result(call, result)
        field = spec.settings.get("field") or self._choose_field(spec, call, count, result)
        if not isinstance(result, dict) or field not in result:
            return result
        changed = dict(result)
        del changed[field]
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "result", "removed_field": field})
        return changed

    def _choose_field(self, spec: FaultSpec, call: Invocation, count: int, result: Any) -> str | None:
        """One that the tool promises, if it says so: a result may lack the others."""
        promised = (call.tool.definition.output_schema or {}).get("required", ())
        fields = sorted(set(result) & set(promised) or result) if isinstance(result, dict) else []
        if not fields:
            return None
        return fields[_stable_number(self.plan.seed, spec.fault_id, spec.tool, count, "field") % len(fields)]

    def _stale_result(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        previous = self._previous_result(call.tool.definition.name)
        if previous is None:
            return (yield Next(call))
        source_call_id, stale = previous
        try:
            result = yield Next(call)
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "result", "source_call_id": source_call_id})
            raise
        self._remember_result(call, result)
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "result", "source_call_id": source_call_id})
        return copy.deepcopy(stale)

    def _partial_write(self, spec: FaultSpec, call: Invocation, count: int) -> Flow:
        hook = call.tool.write_part
        assert hook is not None  # `_why_not` has looked
        try:
            result = yield Do(hook, (call.arguments, self._random(spec, count, "write_part")))
        except BaseException:
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "effect", "hook": "write_part"})
            raise
        self._remember_result(call, result)
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "effect", "hook": "write_part"})
        raise PartialWriteError()

    def _duplicate_delivery(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        executions = 0
        first: Any = None
        first_error: BaseException | None = None
        try:
            first = yield Next(call)
            executions = 1
            self._remember_result(call, first)
        except BaseException as error:
            executions = 1
            first_error = error
            if isinstance(error, asyncio.CancelledError):
                self._mark(spec, call, FaultPhase.AFTER_EFFECT, executions, {"changed": "delivery", "delivery_count": 2})
                raise
        try:
            second = yield Next(call)
            executions = 2
            self._remember_result(call, second)
        except BaseException as error:
            executions = 2
            self._mark(spec, call, FaultPhase.AFTER_EFFECT, executions, {"changed": "delivery", "delivery_count": 2})
            raise error if first_error is None else first_error
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, executions, {"changed": "delivery", "delivery_count": 2})
        if first_error is not None:
            raise first_error
        return second

    def _out_of_order(self, spec: FaultSpec, call: Invocation, count: int) -> Flow:
        """Swap the results of two calls that run at the same time. The first one to end waits for the
        other, whose tool is running, so nothing here depends on a clock."""
        pair, me, inside = (spec.fault_id, (count - spec.on_call) // 2), _Side(call.call_id), _inside.get()
        with self._lock:
            other = self._open.pop(pair, None)
            if other is None:
                self._open[pair] = me
            elif other.call_id not in inside:  # an outer call ends after this one, so do not wait for it
                me.partner, other.partner = other, me
        token = _inside.set(inside | {call.call_id})
        try:
            own = yield Next(call)
        except BaseException:
            self._no_swap(pair, me)
            raise
        finally:
            _inside.reset(token)
        self._remember_result(call, own)
        with self._lock:
            if self._open.get(pair) is me:
                del self._open[pair]
            me.result, me.has_result, other = own, True, me.partner
            there = other is not None and not other.gone
            waits = there and other is not None and not other.has_result
        if other is None:
            return own
        if waits:
            try:
                yield from _wait(me.swapped)
            except BaseException:
                self._no_swap(pair, me)
                raise
            swapped = me.swapped.result()
        else:
            swapped = there and _differ(own, other.result)
            # False too if the other call was cancelled while it waited: then nobody gets this result.
            swapped = _tell(other.swapped, swapped) and swapped
        if not swapped:
            return own
        self._mark(spec, call, FaultPhase.AFTER_EFFECT, 1, {"changed": "delivery", "order": "reversed", "partner_call_id": other.call_id})
        return other.result

    def _no_swap(self, pair: tuple[str, int], me: _Side) -> None:
        with self._lock:
            me.gone = True
            if self._open.get(pair) is me:
                del self._open[pair]
        if me.partner is not None:
            _tell(me.partner.swapped, False)

    def _persistent_crash(self, call: Invocation) -> Flow:
        if False:
            yield Next(call)
        raise ToolProcessCrashed(call.tool.definition.name)

    def _persistent_expiry(self, call: Invocation) -> Flow:
        if False:
            yield Next(call)
        raise AuthenticationExpired(call.tool.definition.name)

    def _child_agent_failure(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        return (yield from self._error_before(spec, call, ChildAgentFailure(), {"hidden": "child_agent", "error_code": "child_agent_failed"}))


__all__ = [
    "AuthenticationExpired",
    "ChildAgentFailure",
    "FaultLayer",
    "FaultPlanError",
    "FaultReport",
    "FAULT_MATRIX",
    "NetworkDisconnected",
    "PartialWriteError",
    "RateLimitError",
    "ToolProcessCrashed",
    "VirtualClock",
    "build_plan",
]
