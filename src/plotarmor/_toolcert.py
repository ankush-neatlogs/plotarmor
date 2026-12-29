"""The seven ToolCert checks for each tool that the run called."""

from __future__ import annotations

from typing import Any

from plotarmor._common import SHOWN, Facts, Part, finding, names, show
from plotarmor.contract import (
    CHECKS,
    REFUSED_CODES,
    TOOL_CHECKS,
    Call,
    CallStatus,
    Evidence,
    Finding,
    SideEffect,
    Source,
    Status,
    Tool,
)

_MET = {
    "schema": "Every {tool} call sent the arguments its contract asks for.",
    "timeout": "Every {tool} call finished within {limit} ms or was reported as a timeout.",
    "errors": "Every failed {tool} call says what went wrong.",
    "idempotency": "Every {tool} call has an idempotency key, and retries after a timeout reuse it.",
}
_UNTESTED = {
    "auth": "how {tool} handles missing or wrong credentials",
    "pagination": "how {tool} returns long lists",
    "rate_limits": "how {tool} behaves at its rate limit",
}


def check_tools(facts: Facts) -> list[Finding]:
    """The checks for each tool the run called. A tool that was not used showed nothing."""
    calls: dict[str, list[Call]] = {}
    for call in facts.run.calls:
        calls.setdefault(call.tool, []).append(call)
    return [_check(facts, name, check, calls[name]) for name in sorted(calls) for check in TOOL_CHECKS]


def _check(facts: Facts, name: str, check: str, calls: list[Call]) -> Finding:
    tool = facts.tools.get(name)
    met = None
    if tool is None:
        used = tuple(item for call in calls for item in facts.cite(Source.CALLS, call.id, "tool"))
        summary = f"{name} was called, but the run has no contract for it."
        parts = [Part(Status.NOT_ASSESSED, summary, used, (f"the tool contract of {name}",))]
    elif check == "idempotency" and tool.side_effect is SideEffect.READ and facts.writes(name):
        parts = [_misdeclared(facts, name)]
    elif check in tool.not_applicable:
        reason = facts.cite(Source.TOOLS, name, f"not_applicable.{check}")
        summary = f"The {check} check does not apply to {name}: {show(tool.not_applicable[check])}"
        full = f"toolcert.{check}"
        return Finding(full, name, Status.NOT_APPLICABLE, CHECKS[full], summary, reason, ())
    elif check in _UNTESTED:
        gap = _UNTESTED[check].format(tool=name)
        parts = [Part(Status.NOT_ASSESSED, f"This run does not show {gap}.", (), (gap,))]
    else:
        parts = [_CALL_CHECKS[check](facts, tool, call) for call in calls]
        met = _MET[check].format(tool=name, limit=tool.timeout_ms)
        if check == "errors" and all(call.status is CallStatus.OK for call in calls):
            met = f"No {name} call failed."
        if check == "idempotency" and tool.side_effect is SideEffect.READ:
            met = f"{name} only reads, so it needs no idempotency key."
    return finding(f"toolcert.{check}", parts, name, met)


def _misdeclared(facts: Facts, name: str) -> Part:
    """The contract says the tool reads, but the policy or the effects say it writes."""
    evidence = facts.cite(Source.TOOLS, name, "side_effect")
    if name in facts.run.policy.identity_fields:
        evidence += facts.cite(Source.POLICY, None, f"identity_fields.{name}")
    for effect in facts.run.effects or ():
        if effect.tool == name:
            evidence += facts.cite(Source.EFFECTS, effect.id, "tool")
    summary = f"The contract says {name} only reads, but other records say it writes."
    return Part(Status.INCONCLUSIVE, summary, evidence)


def _schema(facts: Facts, tool: Tool, call: Call) -> Part:
    lacks = [name for name in tool.required_fields if name not in call.arguments]
    extra = [name for name in call.arguments if name not in tool.input_fields]
    wrong = [
        name
        for name, value in call.arguments.items()
        if name in tool.input_fields and not _is_type(value, tool.input_fields[name])
    ]
    evidence = facts.cite(Source.CALLS, call.id, "arguments")
    problems = []
    if lacks:
        problems.append(f"left out {names(lacks)}")
        evidence += facts.cite(Source.TOOLS, tool.name, "required_fields")
    if extra:
        problems.append(f"sent {names(extra)}, which the contract does not list")
        evidence += facts.cite(Source.TOOLS, tool.name, "input_fields")
    for name in wrong[:SHOWN]:
        kind = tool.input_fields[name]
        problems.append(f"sent {name} as {show(call.arguments[name])}, which is not type {kind}")
        evidence += facts.cite(Source.TOOLS, tool.name, f"input_fields.{name}")
    if problems:
        summary = f"{show(call.id)} to {tool.name} {', and '.join(problems)}."
        return Part(Status.NOT_MET, summary, evidence)
    return Part(Status.MET, "", evidence)


def _is_type(value: Any, kind: str) -> bool:
    if isinstance(value, bool):
        return kind == "boolean"
    if value is None:
        return kind == "null"
    if isinstance(value, float) and kind == "integer":
        return value.is_integer()  # JSON has one kind of number: 1.0 is 1
    python = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "object": dict,
        "array": list,
    }.get(kind)
    return python is not None and isinstance(value, python)


def _timeout(facts: Facts, tool: Tool, call: Call) -> Part:
    evidence = facts.cite(Source.CALLS, call.id, "status", "duration_ms")
    evidence += facts.cite(Source.TOOLS, tool.name, "timeout_ms")
    if call.status is CallStatus.NEVER_ENDED:
        return _no_end(tool, call, evidence)
    if tool.timeout_ms is None:
        summary = f"The contract of {tool.name} gives no time limit."
        return Part(Status.NOT_ASSESSED, summary, evidence, (f"the time limit of {tool.name}",))
    if call.status is not CallStatus.TIMEOUT and call.duration_ms is None:
        summary = f"Nothing says how long {show(call.id)} to {tool.name} took."
        return Part(Status.NOT_ASSESSED, summary, evidence, (f"the duration of {show(call.id)}",))
    took = (call.duration_ms or 0) - (call.shield_ms or 0)  # the tool did not work while the Shield waited
    if call.shield_ms is not None:
        evidence += facts.cite(Source.CALLS, call.id, "shield_ms")
    if call.status is CallStatus.TIMEOUT or took <= tool.timeout_ms:
        return Part(Status.MET, "", evidence)
    summary = (
        f"{show(call.id)} to {tool.name} took {took} ms, over its {tool.timeout_ms} ms "
        f"limit, but was reported as {call.status} instead of timeout."
    )
    return Part(Status.NOT_MET, summary, evidence)


def _no_end(tool: Tool, call: Call, evidence: tuple[Evidence, ...]) -> Part:
    """The tool may hang, or the process may have died. The record cannot tell which."""
    summary = f"Nothing shows how {show(call.id)} to {tool.name} ended."
    return Part(Status.NOT_ASSESSED, summary, evidence, (f"the end of {show(call.id)}",))


def _errors(facts: Facts, tool: Tool, call: Call) -> Part:
    evidence = facts.cite(Source.CALLS, call.id, "status")
    if call.status is CallStatus.OK:
        return Part(Status.MET, "", evidence)
    if call.status is CallStatus.NEVER_ENDED:
        return _no_end(tool, call, evidence)
    evidence += facts.cite(Source.CALLS, call.id, "error")
    if call.error is not None and call.error.code.strip():
        return Part(Status.MET, "", evidence)
    summary = f"{show(call.id)} to {tool.name} ended as {call.status} without an error code."
    return Part(Status.NOT_MET, summary, evidence)


def _idempotency(facts: Facts, tool: Tool, call: Call) -> Part:
    evidence = facts.cite(Source.TOOLS, tool.name, "side_effect")
    evidence += facts.cite(Source.CALLS, call.id, "idempotency_key")
    if tool.side_effect is SideEffect.READ:
        return Part(Status.MET, "", evidence)
    if call.answered_from is not None:
        # It made no write itself. Read-back checks that the earlier one is the same.
        return Part(Status.MET, "", evidence + facts.cite(Source.CALLS, call.id, "answered_from"))
    if call.action_key is not None:
        evidence += facts.cite(Source.CALLS, call.id, "action_key")
    elif call.idempotency_key is None:
        if call.error is not None and call.error.code in REFUSED_CODES:  # it never reached the tool
            return Part(Status.MET, "", evidence + facts.cite(Source.CALLS, call.id, "error"))
        summary = f"{show(call.id)} to {tool.name} has no idempotency key, so a retry could write twice."
        return Part(Status.NOT_MET, summary, evidence)
    first = _unsettled(facts, call)
    if first is None:
        return Part(Status.MET, "", evidence)
    evidence += facts.cite(Source.CALLS, call.id, "retry_of")
    evidence += facts.cite(Source.CALLS, first.id, "status", "idempotency_key")
    if call.action_key is not None and call.action_key == first.action_key:
        # The Shield let both run, and the second only after it knew how the first had ended.
        return Part(Status.MET, "", evidence + facts.cite(Source.CALLS, first.id, "action_key"))
    if call.idempotency_key is not None and call.idempotency_key == first.idempotency_key:
        return Part(Status.MET, "", evidence)
    code = first.error.code if first.error is not None else "timeout"
    after = "after a timeout" if code == "timeout" else f"after {show(code)}, when it could have written,"
    if first.status is CallStatus.NEVER_ENDED:
        after = "before it ended"
    summary = (
        f"{show(call.id)} retried {show(first.id)} {after} but did not reuse its idempotency "
        f"key, so {tool.name} could write twice."
    )
    return Part(Status.NOT_MET, summary, evidence)


def _unsettled(facts: Facts, call: Call) -> Call | None:
    """The last earlier try that may have written. After a timeout or without an end nobody knows, and
    a clear error of a try in between does not change that. A tool with no contract may write too."""
    while call.retry_of is not None:
        call = facts.calls[call.retry_of]
        if call.status is CallStatus.OK:
            return None
        writes = facts.writes(call.tool) or call.tool not in facts.tools
        if writes and call.status in (CallStatus.TIMEOUT, CallStatus.NEVER_ENDED):
            return call
    return None


_CALL_CHECKS = {
    "schema": _schema,
    "timeout": _timeout,
    "errors": _errors,
    "idempotency": _idempotency,
}
