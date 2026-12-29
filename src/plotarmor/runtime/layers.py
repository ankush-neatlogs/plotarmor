"""The two layers of this lane: the recorder, and a guard around the Shield.

Both keep one promise. Whatever goes wrong inside PlotArmor, the agent gets what its tool did.
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from plotarmor.interfaces import Flow, Invocation, Layer, Next, ReadRefused, WriteRefused, error_code
from plotarmor.runtime.effects import effect_names
from plotarmor.runtime.log import StoredRunLog
from plotarmor.runtime.payloads import error_info, field_of, is_secret, payload
from plotarmor.schema import (
    Body,
    Decision,
    ErrorMeaning,
    ExternalAction,
    Mode,
    NoIdentity,
    OnFailure,
    ResultStatus,
    ShieldDecision,
    ToolCall,
    ToolResult,
)
from plotarmor.schema.action import matching_requests
from plotarmor.shield import messages

_logger = logging.getLogger("plotarmor.runtime")


class Execution:
    """The real call to the tool. It remembers whether the tool ran."""

    __slots__ = ("_args", "_function", "_kwargs", "fallback_for", "model_call_id", "ran", "retry_of")

    def __init__(self, function: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self._function, self._args, self._kwargs = function, args, kwargs
        self.ran = False
        self.model_call_id: str | None = None
        self.retry_of: str | None = None
        self.fallback_for: str | None = None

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
    effect_field = tool.effect_id_field
    if effect_field is not None and (effect_id := call.arguments.get(effect_field)) is not None:
        effect_names(call.context).remember(tool, effect_id)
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
    if found is not None:
        effect_names(call.context).remember(tool, found)
    named = isinstance(found, (str, int)) and not isinstance(found, bool) and bool(str(found).strip())
    hidden = tool.effect_id_field in tool.redact or (
        tool.effect_id_field is not None and is_secret(tool.effect_id_field, found)
    )
    return ToolResult(
        call.call_id,
        ResultStatus.OK,
        ms,
        result=payload(result, tool.redact),
        effect_id=str(found) if named and not hidden else None,
        effect_hidden=named and hidden,
    )


def _failure(call: Invocation, error: BaseException, ms: int) -> ToolResult:
    tool = call.tool.definition
    info = error_info(error, call.arguments, tool, known_values=effect_names(call.context).known(tool))
    if isinstance(error, (WriteRefused, ReadRefused)) and not getattr(call.execute, "ran", False):
        status = ResultStatus.REFUSED
    elif not isinstance(error, Exception):  # a cancelled task, Ctrl-C, the end of the program
        status = ResultStatus.CANCELLED
    elif info.code == "timeout":
        status = ResultStatus.TIMEOUT
    else:
        status = ResultStatus.ERROR
    return ToolResult(call.call_id, status, ms, error=info)


class RunGuard:
    """Applies run-wide tool, request, and limit policy before the Shield or the tool."""

    def __init__(self, log: StoredRunLog, context: Any, tools: Mapping[str, Any] | None = None) -> None:
        self._log = log
        self._logs: dict[str, StoredRunLog] = {}
        self._context = context
        self._tools = tools or {}
        self._unknown_told = False
        self._lock = threading.Lock()
        self._started = time.monotonic()
        self._calls = 0
        self._cost = 0.0
        self._unknown_cost = False
        self._started_once = False
        self._request_used: dict[str, int] = {}
        self._request_actions: dict[str, set[str]] = {}
        self._request_inflight: dict[str, set[str]] = {}

    def register_log(self, run_id: str, log: StoredRunLog) -> None:
        with self._lock:
            self._logs[run_id] = log

    def _log_for(self, call: Invocation) -> StoredRunLog:
        return self._logs.get(call.context.run_id, self._log)

    def start(self) -> None:
        with self._lock:
            if self._started_once:
                return
            self._started_once = True
            self._started = time.monotonic()

    def add_cost(self, cost_usd: float | None) -> None:
        with self._lock:
            if cost_usd is None:
                self._unknown_cost = True
            else:
                self._cost += cost_usd

    def _reserve_request(self, call: Invocation) -> tuple[str, str | None, bool] | None:
        requests = matching_requests(call.tool.definition, call.arguments, call.context.requests)
        if not requests:
            return None
        try:
            action_key = ExternalAction.of(call.context, call.tool.definition, dict(call.arguments)).key
        except NoIdentity:
            action_key = None
        repeat = False
        with self._lock:
            for request in requests:
                actions = self._request_actions.setdefault(request.id, set())
                inflight = self._request_inflight.setdefault(request.id, set())
                if action_key is not None and (action_key in actions or action_key in inflight):
                    repeat = True
                    continue
                used = self._request_used.get(request.id, 0)
                if used >= request.count:
                    continue
                self._request_used[request.id] = used + 1
                if action_key is not None:
                    inflight.add(action_key)
                return request.id, action_key, True
        if repeat and requests:
            return requests[0].id, action_key, False
        return None

    def _release_request(self, reservation: tuple[str, str | None, bool] | None) -> None:
        if reservation is None or not reservation[2]:
            return
        request_id, action_key, _ = reservation
        with self._lock:
            if action_key is not None:
                self._request_inflight.setdefault(request_id, set()).discard(action_key)
            used = self._request_used.get(request_id, 0)
            if used <= 1:
                self._request_used.pop(request_id, None)
            else:
                self._request_used[request_id] = used - 1

    def _commit_request(self, reservation: tuple[str, str | None, bool] | None) -> None:
        if reservation is None or not reservation[2]:
            return
        request_id, action_key, _ = reservation
        with self._lock:
            if action_key is not None:
                self._request_inflight.setdefault(request_id, set()).discard(action_key)
                self._request_actions.setdefault(request_id, set()).add(action_key)

    def _failure(self, call: Invocation, error: Exception) -> Flow:
        tool = call.tool.definition
        enforced = (
            call.context.mode is Mode.GUARD
            if not tool.writes
            else tool.on_shield_failure is OnFailure.REFUSE and call.context.mode is Mode.GUARD
        )
        reason = f"the run guard failed: {type(error).__name__}"
        try:
            self._log_for(call).record(ShieldDecision(call.call_id, Decision.SHIELD_FAILED, enforced, reason))
        except Exception:
            pass
        if enforced:
            if tool.writes:
                raise WriteRefused(
                    Decision.SHIELD_FAILED.value,
                    messages.not_checked(None, tool),
                ) from error
            raise ReadRefused(
                Decision.SHIELD_FAILED.value,
                "PlotArmor could not check this read. Stop here and say what is done.",
            ) from error
        return (yield Next(call))

    def handle(self, call: Invocation) -> Flow:
        try:
            decision, refused_by, reason, reservation = self._policy(call)
        except Exception as exc:  # noqa: BLE001 - policy code is a shield boundary
            return (yield from self._failure(call, exc))
        context, tool = call.context, call.tool.definition
        try:
            if decision is not None:
                enforced = context.mode is Mode.GUARD
                self._log_for(call).record(ShieldDecision(call.call_id, decision, enforced, reason, refused_by=refused_by))
                if not enforced:
                    return (yield Next(call))
                text = messages.policy_refusal(
                    decision,
                    tool.name,
                    reason
                    if decision is Decision.REFUSE_LIMIT
                    else _allowed_text(context, tool, self._tools, requests=decision is not Decision.REFUSE_TOOL),
                    writes=tool.writes,
                )
                if tool.writes:
                    raise WriteRefused(decision.value, text)
                raise ReadRefused(decision.value, text)
        except (WriteRefused, ReadRefused):
            raise
        except Exception as exc:  # noqa: BLE001 - policy recording is a shield boundary
            if reservation is not None:
                self._release_request(reservation)
            return (yield from self._failure(call, exc))
        try:
            result = yield Next(call)
        except BaseException as exc:
            no_effect = isinstance(exc, Exception) and tool.errors.get(error_code(exc)) is ErrorMeaning.NO_EFFECT
            if reservation is not None and (not getattr(call.execute, "ran", False) or no_effect):
                self._release_request(reservation)
            elif reservation is not None:
                self._commit_request(reservation)
            raise
        if reservation is not None and not getattr(call.execute, "ran", False):
            self._release_request(reservation)
        elif reservation is not None:
            self._commit_request(reservation)
        return result

    def _policy(self, call: Invocation) -> tuple[Decision | None, str | None, str, tuple[str, str | None, bool] | None]:
        context, tool = call.context, call.tool.definition
        decision: Decision | None = None
        refused_by: str | None = None
        reason = ""
        reservation: tuple[str, str | None, bool] | None = None
        with self._lock:
            self._calls += 1
            elapsed = time.monotonic() - self._started
            over_calls = context.max_calls is not None and self._calls > context.max_calls
            over_time = context.max_seconds is not None and elapsed > context.max_seconds
            over_cost = context.max_cost_usd is not None and (self._unknown_cost or self._cost > context.max_cost_usd)
        if over_calls or over_time or over_cost:
            refused_by = "limit"
            decision = Decision.REFUSE_LIMIT
            details = []
            if over_calls:
                details.append(f"call limit {context.max_calls} is reached")
            if over_time:
                details.append(f"time limit {context.max_seconds:g} seconds is reached")
            if over_cost:
                details.append(
                    "cost is unknown, so the cost limit cannot be kept"
                    if self._unknown_cost
                    else f"cost limit ${context.max_cost_usd:.6f} is reached"
                )
            reason = "; ".join(details)
        elif context.allowed_tools is not None and tool.name not in context.allowed_tools:
            decision, refused_by, reason = (
                Decision.REFUSE_TOOL,
                "tools",
                f"{tool.name} is not in this run's allowed tools",
            )
        elif context.requests_complete and tool.writes:
            if context.requests is None:
                with self._lock:
                    tell_unknown = not self._unknown_told
                    self._unknown_told = True
                if tell_unknown:
                    reason = "the run has no request record, so PlotArmor cannot know what was asked"
                    self._log_for(call).record(
                        ShieldDecision(call.call_id, Decision.REQUESTS_UNKNOWN, False, reason, refused_by="requests")
                    )
                    _logger.warning("%s", reason)
            else:
                reservation = self._reserve_request(call)
                if reservation is None:
                    decision = Decision.REFUSE_NOT_REQUESTED
                    refused_by = "requests"
                    reason = f"{tool.name} is not covered by an available request in this run"
        if decision is not None:
            return decision, refused_by, reason, reservation
        return None, None, "", reservation


def _allowed_text(context: Any, tool: Any, tools: Mapping[str, Any], *, requests: bool = False) -> str:
    if not requests and context.allowed_tools is not None:
        return ", ".join(context.allowed_tools) or "no tools"
    if context.requests is None:
        return "the recorded request list, which is unknown"
    visible = []
    for request in context.requests:
        request_tool = tools.get(request.tool)
        redact = request_tool.definition.redact if request_tool is not None else tuple(request.fields)
        fields = [f"{name}={value!r}" for name, value in request.fields.items() if name not in redact]
        visible.append(f"{request.tool} ({', '.join(fields)})" if fields else request.tool)
    return ", ".join(visible) or "nothing"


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
        flow: Flow | None = None
        while True:
            try:
                flow = flow or self._shield.handle(call)
                step = flow.send(value) if error is None else flow.throw(error)
            except StopIteration as done:
                if not ran and not observing:
                    return done.value  # the answer to a repeat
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
                    result = yield Next(call)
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
        return result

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
