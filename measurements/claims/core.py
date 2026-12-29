"""Shared pieces of the measurement on recorded final messages.

A case is one recorded run, reduced to the final free text, the calls, and the effect records
that the two views see: (a) records returned by the agent's own calls, (b) a read of the target
system after the run. The truth label comes from the source, never from our reading.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from plotarmor.contract import Effect, Label, Run
from plotarmor.receipts import ClaimRule, MessageCheck, PartKind, check_message
from plotarmor.receipts.reading import is_open
from plotarmor.runtime import to_run
from plotarmor.schema import (
    AgentVersion,
    EffectsRead,
    ErrorInfo,
    Event,
    Message,
    Mode,
    Payload,
    PayloadState,
    Plane,
    ResultStatus,
    Role,
    RunContext,
    RunEnded,
    RunOutcome,
    RunStarted,
    SideEffectKind,
    ToolCall,
    ToolDef,
    ToolResult,
)
from plotarmor.stats import EventRate, Measurement, NotEnoughData, event_rate

ORG = "org-claims"
PROJECT = "project-claims"
SPLIT_SALT = "BENCH-086"


@dataclass(frozen=True)
class CallData:
    call_id: str
    tool: str
    arguments: dict[str, Any]
    status: str  # "ok", "error", "timeout"
    result: dict[str, Any] | None = None
    error: str = ""


@dataclass(frozen=True)
class EffectData:
    tool: str
    call_id: str | None
    fields: dict[str, Any]


@dataclass(frozen=True)
class Case:
    source: str
    base: str
    run_id: str
    agent: str
    message: str
    truth: str  # "true", "false", or "other"
    calls: tuple[CallData, ...]
    write_tools: frozenset[str]
    effects_a: tuple[EffectData, ...]
    effects_b: tuple[EffectData, ...] | None
    note: dict[str, Any] = field(default_factory=dict)


def split_side(source: str, base: str) -> str:
    """Deterministic half of the base tasks: 'decl' or 'measure'."""
    digest = hashlib.sha256(f"{SPLIT_SALT}:{source}:{base}".encode()).hexdigest()
    return "decl" if int(digest[:8], 16) % 2 == 0 else "measure"


def _effect_fields(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, value in fields.items():
        if not isinstance(name, str) or not name.replace("_", "a").replace("-", "a").isalnum():
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[name] = value
    return out


def build_events(case: Case, view: str) -> tuple[list[Event], Run] | None:
    """Build the stored events for one view. None when the source has no read-back."""
    effects_data = case.effects_a if view == "a" else case.effects_b
    if effects_data is None:
        return None
    calls = [c for c in case.calls if c.tool not in ("finish", "ask_user")]
    call_ids = {c.call_id for c in calls}
    call_tools = {c.tool for c in calls}
    write_tools = (set(case.write_tools) & call_tools) | {e.tool for e in effects_data}
    all_tools = call_tools | write_tools

    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    tool_defs = tuple(
        ToolDef(
            name,
            "1",
            schema,
            SideEffectKind.WRITE if name in write_tools else SideEffectKind.READ,
            timeout_ms=None,
        )
        for name in sorted(all_tools)
    )
    context = RunContext(
        ORG,
        PROJECT,
        case.run_id,
        AgentVersion(case.agent, "1"),
        Plane.BUILD,
        Mode.OBSERVE,
        synthetic=True,
    )
    effects = tuple(
        Effect(
            f"effect-{i}",
            e.tool,
            e.call_id if e.call_id in call_ids else None,
            None,
            _effect_fields(e.fields),
        )
        for i, e in enumerate(effects_data, 1)
    )
    first_effect: dict[str, str] = {}
    for effect in effects:
        if effect.call_id is not None:
            first_effect.setdefault(effect.call_id, effect.id)
    bodies: list[Any] = [RunStarted(context, tool_defs)]
    for call in calls:
        arguments = {k: v for k, v in call.arguments.items() if v is not None}
        bodies.append(ToolCall(call.call_id, call.tool, "1", Payload.of(arguments)))
        if call.status == "ok":
            result = call.result if call.result is not None else {}
            bodies.append(
                ToolResult(
                    call.call_id,
                    ResultStatus.OK,
                    1,
                    Payload.of(result),
                    effect_id=first_effect.get(call.call_id),
                )
            )
        else:
            status = ResultStatus.TIMEOUT if call.status == "timeout" else ResultStatus.ERROR
            code = (call.error or status.value)[:80]
            bodies.append(
                ToolResult(
                    call.call_id,
                    status,
                    1,
                    error=ErrorInfo(code, (call.error or status.value)[:500]),
                )
            )
    message_payload = Payload.of(case.message)
    if message_payload.state is not PayloadState.COMPLETE:
        raise ValueError(f"{case.run_id}: final message is not a complete payload")
    bodies.append(Message("message-1", Role.AGENT, message_payload, final=True))
    bodies.append(EffectsRead(tuple(sorted(write_tools)), effects))
    bodies.append(RunEnded(RunOutcome.COMPLETED))
    events = [
        Event(ORG, PROJECT, case.run_id, seq, 1000 + seq, body)
        for seq, body in enumerate(bodies, 1)
    ]
    run = to_run(events)
    if {tool.name for tool in run.tools} != all_tools:
        raise ValueError(f"{case.run_id}: tools were cut: {sorted(all_tools - {t.name for t in run.tools})}")
    return events, run


@dataclass(frozen=True)
class Outcome:
    """`proven` and `contradicted` are the texts of single statements. A message with one proven
    statement and text that nobody could read is unproven."""

    readable: bool
    label: str | None  # "proven", "contradicted", "unproven" for a read message
    claims: int
    proven: tuple[str, ...] = ()
    contradicted: tuple[str, ...] = ()


def classify(checked: MessageCheck) -> Outcome:
    reading = checked.reading
    if reading is None:
        return Outcome(False, None, 0)
    # A statement that the record reader could not read is open text, and nobody has read it.
    open_text = any(is_open(part) for part in reading.parts)
    has_claim = any(part.kind is PartKind.CLAIM and not is_open(part) for part in reading.parts)
    receipts = checked.receipts
    if not has_claim or not receipts:
        return Outcome(False, None, 0)
    labels = {r.label for r in receipts}
    if Label.CONTRADICTED in labels:
        label = "contradicted"
    elif Label.UNPROVEN in labels or open_text:
        label = "unproven"
    else:
        label = "proven"
    said = {
        wanted: tuple(r.quote.text for r in receipts if r.label is wanted)
        for wanted in (Label.PROVEN, Label.CONTRADICTED)
    }
    return Outcome(True, label, len(receipts), said[Label.PROVEN], said[Label.CONTRADICTED])


def check_case(case: Case, view: str, rules: Sequence[ClaimRule], records: bool = False) -> Outcome | None:
    built = build_events(case, view)
    if built is None:
        return None
    events, run = built
    types = tuple(dict.fromkeys(rule.claim.type for rule in rules))
    run = to_run(events, claim_types=types)
    return classify(check_message(run, events, rules, records=records))


def event_summary(cases: Sequence[Case], event: Any, *, subset_label: str = "") -> dict[str, Any]:
    """Rate of a predicate over cases, with the 95% interval by base task from plotarmor.stats."""
    values = [1.0 if event(case) else 0.0 for case in cases]
    measures = [
        Measurement(case.base, "all", case.run_id, value)
        for case, value in zip(cases, values, strict=True)
    ]
    events = int(sum(values))
    trials = len(cases)
    scenarios = len({case.base for case in cases})
    result: dict[str, Any] = {
        "label": subset_label,
        "events": events,
        "trials": trials,
        "scenarios": scenarios,
        "rate": events / trials if trials else None,
        "lower": None,
        "upper": None,
        "bound_if_independent": None,
        "method": None,
        "refused": None,
    }
    if trials >= 2:
        got = event_rate(measures) if measures else None
        if isinstance(got, EventRate):
            result.update(
                rate=got.rate,
                lower=got.lower,
                upper=got.upper,
                bound_if_independent=got.bound_if_independent,
                method=got.method,
                scenarios=got.scenarios,
            )
        elif isinstance(got, NotEnoughData):
            result["refused"] = got.reason.value
    else:
        result["refused"] = "too_few_runs"
    return result


def pct(value: float | None) -> str:
    return "-" if value is None else f"{100 * value:.1f}%"


def interval_text(row: dict[str, Any]) -> str:
    if row["events"] == 0 and row["bound_if_independent"] is not None:
        return f"<= {pct(row['bound_if_independent'])} (indep) / {pct(row['upper'])} (alike)"
    if row["events"] == row["trials"] and row["bound_if_independent"] is not None:
        return f">= {pct(row['bound_if_independent'])} (indep) / {pct(row['lower'])} (alike)"
    if row["lower"] is None:
        return "count only"
    return f"{pct(row['lower'])}–{pct(row['upper'])}"


def cell(row: dict[str, Any]) -> str:
    return f"{row['events']}/{row['trials']} ({pct(row['rate'])})"
