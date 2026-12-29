"""The two layers of this lane: the recorder, and a guard around the Shield.

Both keep one promise. Whatever goes wrong inside PlotArmor, the agent gets what its tool did.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable
from typing import Any

from plotarmor.interfaces import Flow, Invocation, Layer, Next, WriteRefused
from plotarmor.runtime.log import StoredRunLog
from plotarmor.runtime.payloads import error_info, field_of, payload
from plotarmor.schema import (
    Body,
    Decision,
    Mode,
    OnFailure,
    ResultStatus,
    ShieldDecision,
    ToolCall,
    ToolResult,
)


class Execution:
    """The real call to the tool. It remembers whether the tool ran."""

    __slots__ = ("_args", "_function", "_kwargs", "fallback_for", "model_call_id", "ran", "retry_of")

    def __init__(self, function: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self._function, self._args, self._kwargs = function, args, kwargs
        self.ran = False
        self.model_call_id: str | None = None
        self.retry_of: str | None = None
        self.fallback_for: str | None = None

    def with_argument(self, name: str, value: Any) -> Callable[[], Any]:
        """Call the original function with one bound argument replaced."""
        signature = inspect.signature(self._function)
        bound = signature.bind(*self._args, **self._kwargs)
        bound.arguments[name] = value
        return lambda: self._function(*bound.args, **bound.kwargs)

    def __call__(self) -> Any:
        self.ran = True
        return self._function(*self._args, **self._kwargs)


def is_unfinished(result: Any) -> bool:
    """The tool returned something that does its work later, so nobody knows yet how it ends."""
    return inspect.isawaitable(result) or inspect.isgenerator(result) or inspect.isasyncgen(result)


class Recorder:
    """Stores a call before it goes on, and what the agent received when it comes back."""

    def __init__(self, log: StoredRunLog) -> None:
        self._log = log

    def handle(self, call: Invocation) -> Flow:
        self._store(lambda: _call(call))
        started = time.perf_counter_ns()
        try:
            result = yield Next(call)
        except BaseException as error:
            ms = _ms_since(started)
            # `failed` and not `error`: Python deletes the name `error` after this block.
            self._store(lambda failed=error: _failure(call, failed, ms))  # type: ignore[misc]
            raise
        if not is_unfinished(result):
            ms = _ms_since(started)
            self._store(lambda: _success(call, result, ms))
        return result

    def _store(self, make: Callable[[], Body]) -> None:
        try:
            body = make()
        except Exception as exc:  # noqa: BLE001 - such as an object that fails when it is read
            self._log.lose(exc)
        else:
            self._log.record(body)


def _ms_since(started: int) -> int:
    return (time.perf_counter_ns() - started) // 1_000_000


def _call(call: Invocation) -> ToolCall:
    tool, about = call.tool.definition, call.execute
    key = call.arguments.get(tool.key_argument) if tool.key_argument else None
    if tool.key_argument in tool.redact or isinstance(key, bool) or not isinstance(key, (str, int)):
        key = None
    return ToolCall(
        call.call_id,
        tool.name,
        tool.version,
        payload(dict(call.arguments), tool.redact),
        idempotency_key=str(key) if key is not None and str(key).strip() else None,
        model_call_id=getattr(about, "model_call_id", None),
        retry_of=getattr(about, "retry_of", None),
        fallback_for=getattr(about, "fallback_for", None),
    )


def _success(call: Invocation, result: Any, ms: int) -> ToolResult:
    tool = call.tool.definition
    found = None if tool.effect_id_field is None else field_of(result, tool.effect_id_field)
    named = isinstance(found, (str, int)) and not isinstance(found, bool) and bool(str(found).strip())
    hidden = tool.effect_id_field in tool.redact
    return ToolResult(
        call.call_id,
        ResultStatus.OK,
        ms,
        result=payload(result, tool.redact),
        effect_id=str(found) if named and not hidden else None,
        effect_hidden=named and hidden,
    )


def _failure(call: Invocation, error: BaseException, ms: int) -> ToolResult:
    info = error_info(error, call.arguments, call.tool.definition)
    if isinstance(error, WriteRefused) and not getattr(call.execute, "ran", False):
        status = ResultStatus.REFUSED
    elif not isinstance(error, Exception):  # a cancelled task, Ctrl-C, the end of the program
        status = ResultStatus.CANCELLED
    elif info.code == "timeout":
        status = ResultStatus.TIMEOUT
    else:
        status = ResultStatus.ERROR
    return ToolResult(call.call_id, status, ms, error=info)


class ShieldGuard:
    """Runs the Shield so that a fault in it, or in its store, cannot do harm.

    - Reads go straight on.
    - In observe mode the agent always gets what the tool did, whatever the Shield says or raises.
    - In guard mode the Shield decides. If it breaks before the write, `on_shield_failure` applies,
      and after the write the agent gets the tool's answer.
    """

    def __init__(self, shield: Layer, log: StoredRunLog) -> None:
        self._shield = shield
        self._log = log

    def handle(self, call: Invocation) -> Flow:
        if not call.tool.definition.writes:
            return (yield Next(call))
        observing = call.context.mode is Mode.OBSERVE
        ran = False
        result: Any = None
        failure: BaseException | None = None
        broken: Exception | None = None
        value: Any = None
        error: BaseException | None = None
        shield_value: Any = None
        shield_returned = False
        flow: Flow | None = None
        while True:
            try:
                flow = flow or self._shield.handle(call)
                step = flow.send(value) if error is None else flow.throw(error)
            except StopIteration as done:
                if not ran and not observing:
                    return done.value  # the answer to a repeat
                shield_value, shield_returned = done.value, True
                break
            except WriteRefused as exc:
                if not ran and not observing:
                    raise
                broken = exc if exc is not failure and not observing else None
                break
            except Exception as exc:  # noqa: BLE001 - it is the tool's own error, or PlotArmor broke
                broken = exc if exc is not failure else None
                break
            except BaseException as exc:
                if exc is failure:
                    break
                raise
            value = error = None
            if isinstance(step, Next):
                if ran:
                    broken = RuntimeError("the Shield tried to run the tool twice")
                    flow.close()
                    break
                ran = True
                try:
                    result = yield Next(step.call)
                except BaseException as exc:  # noqa: BLE001 - raised again below
                    failure = error = exc
                else:
                    # Work that has not ended must not be stored as done.
                    value = result
                    if is_unfinished(result):
                        error = TypeError("the tool returned before its work was done")
            elif observing:
                broken = RuntimeError("the Shield tried to wait or read in observe mode")
                flow.close()
                break
            else:
                try:
                    value = yield step
                except BaseException as exc:  # noqa: BLE001 - the Shield decides
                    error = exc
        if broken is not None and not is_unfinished(result):
            self._report(call, broken, ran or observing)
        if not ran:
            if broken is not None and not observing:
                self._refuse_if_asked(call, broken)
            return (yield Next(call))
        if failure is not None:
            try:
                raise failure
            finally:
                failure = error = None  # or the error and this frame would keep each other alive
        return shield_value if shield_returned else result

    def _report(self, call: Invocation, broken: Exception, goes_on: bool) -> None:
        allow = call.tool.definition.on_shield_failure is OnFailure.ALLOW
        reason = f"the Shield failed: {type(broken).__name__}"
        enforced = not goes_on and not allow
        self._log.record(ShieldDecision(call.call_id, Decision.SHIELD_FAILED, enforced, reason))

    def _refuse_if_asked(self, call: Invocation, broken: Exception) -> None:
        tool = call.tool.definition
        if tool.on_shield_failure is OnFailure.REFUSE:
            message = (
                f"{tool.name} was not run, because PlotArmor could not check whether it already "
                "happened. Do not try again. Tell a person."
            )
            raise WriteRefused(Decision.SHIELD_FAILED.value, message) from broken


class Unprotected:
    """In place of the Shield for a call outside any run: nobody knows which work it belongs to."""

    def __init__(self, log: StoredRunLog) -> None:
        self._log = log

    def handle(self, call: Invocation) -> Flow:
        if call.tool.definition.writes:
            reason = "the call was outside a run, so a repeat of it cannot be recognized"
            self._log.record(ShieldDecision(call.call_id, Decision.UNPROTECTED, False, reason))
        return (yield Next(call))
