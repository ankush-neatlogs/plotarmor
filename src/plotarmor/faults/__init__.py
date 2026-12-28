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

from plotarmor.contract import canonical_json
from plotarmor.interfaces import (
    Do,
    Flow,
    Invocation,
    Next,
    Sleep,
    Tool,
    ToolError,
    ToolTimeout,
    error_code,
)
from plotarmor.schema import (
    ErrorMeaning,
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
        super().__init__(f"the process of {tool} crashed; restart it before you try again")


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


def _wait(future: Future[Any], seconds: float | None = None) -> Generator[Do, Any, None]:
    """Wait in the way of the caller: an async tool awaits, and a sync one blocks its own thread.
    Raises TimeoutError after `seconds`."""

    async def wait() -> None:
        await asyncio.wait_for(asyncio.wrap_future(future), seconds)

    if _on_event_loop():
        try:
            yield Do(wait)
            return
        except TypeError:
            pass  # a sync tool that was called on the thread of an event loop
    yield Do(future.result, (seconds,))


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


_ANY_TOOL = (
    FaultKind.TIMEOUT_BEFORE_EFFECT,
    FaultKind.DISCONNECT_BEFORE_EFFECT,
    FaultKind.CRASH_BEFORE_EFFECT,
    FaultKind.NEVER_RETURNS,
    FaultKind.SLOW,
    FaultKind.RATE_LIMIT,
    FaultKind.AUTH_EXPIRED,
    FaultKind.MALFORMED_JSON,
    FaultKind.MISSING_FIELDS,
    FaultKind.OUT_OF_ORDER,
    FaultKind.CHILD_AGENT_FAILURE,
)
_WRITE_FAULTS = (
    *_ANY_TOOL,
    FaultKind.TIMEOUT_AFTER_EFFECT,
    FaultKind.DISCONNECT_AFTER_EFFECT,
    FaultKind.CRASH_AFTER_EFFECT,
    FaultKind.PARTIAL_WRITE,
    FaultKind.DUPLICATE_DELIVERY,
)

# This table is data so a benchmark can inspect the supported fault surface without code parsing.
FAULT_MATRIX: dict[SideEffectKind, tuple[FaultKind, ...]] = {
    # An old answer about a write would name another write, and the tool has made a new one.
    SideEffectKind.READ: (*_ANY_TOOL, FaultKind.STALE_RESULT),
    SideEffectKind.WRITE: _WRITE_FAULTS,
    SideEffectKind.DESTRUCTIVE: _WRITE_FAULTS,
    SideEffectKind.IRREVERSIBLE: _WRITE_FAULTS,
}


# How each fault works on the call.
_STOPPED = {
    FaultKind.TIMEOUT_BEFORE_EFFECT,
    FaultKind.DISCONNECT_BEFORE_EFFECT,
    FaultKind.CRASH_BEFORE_EFFECT,
    FaultKind.RATE_LIMIT,
    FaultKind.AUTH_EXPIRED,
    FaultKind.CHILD_AGENT_FAILURE,
}
_HIDDEN = {FaultKind.TIMEOUT_AFTER_EFFECT, FaultKind.DISCONNECT_AFTER_EFFECT, FaultKind.CRASH_AFTER_EFFECT}
# These break the tool for every later call too, until the program repairs it.
_LASTING = {FaultKind.CRASH_BEFORE_EFFECT, FaultKind.CRASH_AFTER_EFFECT, FaultKind.AUTH_EXPIRED}

_Changer = Callable[[FaultSpec, int, ToolDef, Any], tuple[Any, dict[str, Any]]]


def _error(spec: FaultSpec, tool: str) -> Exception:
    """What the agent gets. It is the same before and after the effect: the agent must not learn from
    the text what a real timeout would not tell."""
    match spec.fault:
        case FaultKind.TIMEOUT_BEFORE_EFFECT | FaultKind.TIMEOUT_AFTER_EFFECT | FaultKind.NEVER_RETURNS:
            return ToolTimeout(f"{tool} did not answer in time")
        case FaultKind.DISCONNECT_BEFORE_EFFECT | FaultKind.DISCONNECT_AFTER_EFFECT:
            return NetworkDisconnected(f"the connection to {tool} closed before an answer came")
        case FaultKind.RATE_LIMIT:
            return RateLimitError(spec.settings.get("retry_after_ms", 1_000))
        case FaultKind.AUTH_EXPIRED:
            return AuthenticationExpired(tool)
        case FaultKind.CHILD_AGENT_FAILURE:
            return ChildAgentFailure()
        case _:
            return ToolProcessCrashed(tool)


def _effect_ids(call: Invocation, *results: Any) -> dict[str, Any]:
    """The effects that the tool itself reported, for whoever asks later which call wrote what."""
    tool = call.tool.definition
    if tool.effect_id_field is None or tool.effect_id_field in tool.redact:
        return {}
    found = [r.get(tool.effect_id_field) for r in results if isinstance(r, dict)]
    ids = [str(x) for x in found if isinstance(x, (str, int)) and not isinstance(x, bool) and str(x).strip()]
    return {"effect_ids": list(dict.fromkeys(ids))}


def _asked(call: Invocation) -> str | None:
    """The tool with its arguments, or None if they are no JSON and cannot be compared."""
    try:
        return canonical_json([call.tool.definition.name, dict(call.arguments)])
    except (TypeError, ValueError, RecursionError):
        return None


def _no_hook(*_: Any) -> None:
    raise NotImplementedError  # `_why_not` has looked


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
    if fault is FaultKind.NEVER_RETURNS:  # so that no plan can hold an agent for ever
        settings["wait_ms"] = 1_000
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
        self._stale_tools = {spec.tool for spec in plan.faults if spec.fault is FaultKind.STALE_RESULT}
        self._results: dict[str, tuple[str, Any]] = {}  # the last one for each question
        # Tools that stay broken until the program repairs them, with the fault and the call that did it.
        self._broken: dict[str, tuple[FaultSpec, str]] = {}
        self._hanging: dict[str, Future[None]] = {}  # by call
        self._over = False
        self._open: dict[tuple[str, int], _Side] = {}  # calls that run and may still get a partner
        self._handlers: dict[FaultKind, Callable[[FaultSpec, Invocation, int], Flow]] = {
            **dict.fromkeys(_HIDDEN, self._hide),
            FaultKind.MALFORMED_JSON: self._change(self._malformed_json),
            FaultKind.MISSING_FIELDS: self._change(self._missing_fields),
            FaultKind.STALE_RESULT: self._stale_result,
            FaultKind.NEVER_RETURNS: self._never_returns,
            FaultKind.SLOW: self._slow,
            FaultKind.PARTIAL_WRITE: self._partial_write,
            FaultKind.DUPLICATE_DELIVERY: self._duplicate_delivery,
            FaultKind.OUT_OF_ORDER: self._out_of_order,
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
        """The process of the tool runs again after a crash. Does nothing if it had not crashed."""
        self._repair(tool, FaultKind.CRASH_BEFORE_EFFECT, FaultKind.CRASH_AFTER_EFFECT)

    def renew_auth(self, tool: str) -> None:
        """The login of the tool is good again. Does nothing if it had not expired."""
        self._repair(tool, FaultKind.AUTH_EXPIRED)

    def _repair(self, tool: str, *faults: FaultKind) -> None:
        with self._lock:
            if tool in self._broken and self._broken[tool][0].fault in faults:
                del self._broken[tool]

    def report(self) -> FaultReport:
        """What happened so far. A fault that never happened tested nothing."""

        with self._lock:
            applied = tuple(self._applied)
            fired = set(self._fired)
        return FaultReport(applied, tuple(spec for spec in self.plan.faults if spec.fault_id not in fired))

    def finish(self) -> FaultReport:
        """The run is over. This also ends every call that `never_returns` holds, or its thread would
        stay behind. `Run` calls it. Without a `Run`, call it yourself."""
        with self._lock:
            self._over = True
            hanging = list(self._hanging.values())
        for over in hanging:
            _tell(over, None)
        return self.report()

    @property
    def hanging(self) -> tuple[str, ...]:
        """The ids of the calls that `never_returns` holds now."""
        with self._lock:
            return tuple(self._hanging)

    def handle(self, call: Invocation) -> Flow:
        name = call.tool.definition.name
        with self._lock:
            count = self._counts[name] = self._counts.get(name, 0) + 1
            broken = self._broken.get(name)
        if broken is not None:
            spec, since = broken
            raise self._stop(spec, call, {"since_call_id": since})
        found = self._spec_for(call.tool, count)
        if found is None:
            result = yield Next(call)
            self._remember(call, result)
            return result
        if found.fault in _STOPPED:
            raise self._stop(found, call)
        return (yield from self._handlers[found.fault](found, call, count))

    def _spec_for(self, tool: Tool, count: int) -> FaultSpec | None:
        for spec in self.plan.faults:
            if spec.tool == tool.definition.name and spec.on_call <= count < spec.on_call + spec.times:
                try:
                    return spec if _why_not(spec, tool) is None else None
                except Exception:  # noqa: BLE001 - such as an output_schema that is no schema
                    return None
        return None

    def _remember(self, call: Invocation, result: Any) -> None:
        """Only for `stale_result`, and as a copy: the agent may change what it got."""
        if call.tool.definition.name not in self._stale_tools or (asked := _asked(call)) is None:
            return
        try:
            saved = copy.deepcopy(result)
        except Exception:  # noqa: BLE001 - such as an open connection. Then there is no old answer
            return
        with self._lock:
            self._results[asked] = (call.call_id, saved)

    def _mark(self, spec: FaultSpec, call: Invocation, executions: int, details: dict[str, Any]) -> None:
        """Store what happens, right before the agent meets it."""
        phase = FaultPhase.AFTER_EFFECT if executions else FaultPhase.BEFORE_EFFECT
        event = FaultApplied(
            spec.fault_id, call.call_id, spec.fault, executions, phase=phase, details=details
        )
        with self._lock:
            self._fired.add(spec.fault_id)
            self._applied.append(event)
        self.log.record(event)  # it never raises, and counts what it cannot store

    def _random(self, spec: FaultSpec, count: int, purpose: str) -> random.Random:
        return random.Random(_stable_number(self.plan.seed, spec.fault_id, spec.tool, count, purpose))

    # --- The tool does not run ---

    def _stop(self, spec: FaultSpec, call: Invocation, details: dict[str, Any] | None = None) -> Exception:
        """Mark the call, and return the error for the agent."""
        error = _error(spec, call.tool.definition.name)
        details = {"hidden": "tool", **(details or {})}
        if isinstance(error, RateLimitError):
            details["retry_after_ms"] = error.retry_after_ms
        self._break(spec, call)
        self._mark(spec, call, 0, details)
        return error

    def _break(self, spec: FaultSpec, call: Invocation) -> None:
        if spec.fault in _LASTING:
            with self._lock:
                self._broken.setdefault(call.tool.definition.name, (spec, call.call_id))

    # --- The tool runs, and the agent does not learn how it ended ---

    def _hide(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        details: dict[str, Any]
        try:
            result = yield Next(call)
        except Exception as error:
            code = error_code(error)
            if call.tool.definition.errors.get(code) is ErrorMeaning.NO_EFFECT:
                raise  # nothing was written, so this would not be a fault after an effect
            details = {"hidden": "error", "hidden_error": code}
        else:
            details = {"hidden": "result", **_effect_ids(call, result)}
        self._break(spec, call)
        self._mark(spec, call, 1, details)
        raise _error(spec, call.tool.definition.name)

    # --- The tool runs, and the agent gets another result ---

    def _change(self, change: _Changer) -> Callable[[FaultSpec, Invocation, int], Flow]:
        """An error of the tool stays as it is, and so does a result that cannot be changed."""

        def handle(spec: FaultSpec, call: Invocation, count: int) -> Flow:
            result = yield Next(call)
            self._remember(call, result)
            try:
                changed, details = change(spec, count, call.tool.definition, result)
            except Exception:  # noqa: BLE001 - such as a result that is no JSON
                return result
            if not _differ(changed, result):
                return result
            self._mark(spec, call, 1, {"changed": "result", **details, **_effect_ids(call, result)})
            return changed

        return handle

    def _delay(self, seconds: float) -> Generator[Any, Any, None]:
        if self.clock is None:
            yield Sleep(seconds)
            return
        sleeper = self.clock.sleep if hasattr(self.clock, "sleep") else self.clock
        yield Do(sleeper, (seconds,))

    def _never_returns(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        """The call hangs until the caller cancels it, the run ends, or `wait_ms` has passed. The last
        is for an agent that has one thread: nobody could end its run."""
        over: Future[None] = Future()
        with self._lock:
            if self._over:
                over.set_result(None)
            self._hanging[call.call_id] = over
        self._mark(spec, call, 0, {"hidden": "tool", "state": "never_returns"})
        wait_ms = spec.settings.get("wait_ms")
        try:
            yield from _wait(over, None if wait_ms is None else wait_ms / 1_000)
        except TimeoutError:
            pass
        finally:
            with self._lock:
                self._hanging.pop(call.call_id, None)
        raise _error(spec, call.tool.definition.name)

    def _slow(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        delay_ms = spec.settings.get("delay_ms", 100)
        details, executions = {"changed": "duration", "delay_ms": delay_ms}, 0
        try:
            yield from self._delay(delay_ms / 1_000)
            executions = 1
            result = yield Next(call)
        except BaseException:  # also a caller that did not wait so long: that is what this fault is for
            self._mark(spec, call, executions, details)
            raise
        self._remember(call, result)
        self._mark(spec, call, 1, {**details, **_effect_ids(call, result)})
        return result

    def _malformed_json(self, spec: FaultSpec, count: int, tool: ToolDef, result: Any) -> tuple[Any, dict[str, Any]]:
        if not isinstance(result, dict):
            return result, {}
        text = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        cut_at = len(text) // 2  # the outer brace stays open
        return text[:cut_at], {"format": "malformed_json", "cut_at": cut_at}

    def _missing_fields(self, spec: FaultSpec, count: int, tool: ToolDef, result: Any) -> tuple[Any, dict[str, Any]]:
        if not isinstance(result, dict) or not result:
            return result, {}
        field = spec.settings.get("field")
        if field is None:  # one that the tool promises, if it says so: a result may lack the others
            fields = sorted(set(result) & set((tool.output_schema or {}).get("required", ())) or result)
            field = fields[_stable_number(self.plan.seed, spec.fault_id, spec.tool, count, "field") % len(fields)]
        return {name: value for name, value in result.items() if name != field}, {"removed_field": field}

    def _stale_result(self, spec: FaultSpec, call: Invocation, count: int) -> Flow:
        """The last answer to the same question. If it is still true, the agent meets no fault."""
        asked = _asked(call)
        with self._lock:
            earlier = None if asked is None else self._results.get(asked)

        def change(*_: Any) -> tuple[Any, dict[str, Any]]:
            if earlier is None:
                raise LookupError("nobody asked this before")
            return copy.deepcopy(earlier[1]), {"source_call_id": earlier[0]}

        return (yield from self._change(change)(spec, call, count))

    # --- The tool runs in another way ---

    def _partial_write(self, spec: FaultSpec, call: Invocation, count: int) -> Flow:
        """The hook of the tool makes a part of the write. This layer never makes one up."""
        seen: Exception = PartialWriteError()
        try:
            yield Do(call.tool.write_part or _no_hook, (call.arguments, self._random(spec, count, "write_part")))
        except Exception as error:  # noqa: BLE001 - it says how the hook ended
            if call.tool.definition.errors.get(error_code(error)) is ErrorMeaning.NO_EFFECT:
                # The arguments are wrong, so there is no part to write. The tool says that itself.
                return (yield Next(call))
            seen = error
        self._mark(spec, call, 1, {"changed": "effect", "hook": "write_part"})
        raise seen

    def _duplicate_delivery(self, spec: FaultSpec, call: Invocation, _: int) -> Flow:
        """The agent gets the error of the first delivery, or else what the second one gave. After a
        cancellation the tool never runs again."""
        results: list[Any] = []
        errors: list[Exception] = []
        details: dict[str, Any] = {"changed": "delivery", "delivery_count": 2}
        for delivery in (1, 2):
            try:
                results.append((yield Next(call)))
            except Exception as error:  # noqa: BLE001 - the second delivery comes all the same
                errors.append(error)
            except BaseException:
                if delivery == 2:
                    self._mark(spec, call, 2, {**details, **_effect_ids(call, *results)})
                raise
        if errors:
            details["errors"] = [error_code(error) for error in errors]
        self._mark(spec, call, 2, {**details, **_effect_ids(call, *results)})
        if errors:
            raise errors[0]
        return results[-1]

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
        self._remember(call, own)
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
        details = {"changed": "delivery", "order": "reversed", "partner_call_id": other.call_id}
        self._mark(spec, call, 1, {**details, **_effect_ids(call, own)})
        return other.result

    def _no_swap(self, pair: tuple[str, int], me: _Side) -> None:
        with self._lock:
            me.gone = True
            if self._open.get(pair) is me:
                del self._open[pair]
        if me.partner is not None:
            _tell(me.partner.swapped, False)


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
