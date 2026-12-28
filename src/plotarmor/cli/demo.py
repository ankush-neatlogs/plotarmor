"""`plotarmor demo`: two refunds against one.

The same agent gets the same request three times, and the same fault hits it each time: the refund
is written, and the answer is lost. Only PlotArmor's switches differ. What happened is counted in the
ledger of the fake payment system, and PlotArmor's verdicts come from `check_run` on the events that
were recorded in that run. If the two disagree, the command fails.
"""

from __future__ import annotations

import errno
import json
import re
import sys
import textwrap
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, DifferentInputs, InProcessAgent, Trial, run_trial, same_inputs
from plotarmor.contract import Effect, Request, Run, RunResult, Status, Verdict, canonical_json
from plotarmor.interfaces import AgentAdapter, AgentTool
from plotarmor.models import ModelResponse, ScriptedClient, TokenUsage
from plotarmor.models import ToolCall as ModelToolCall
from plotarmor.receipts import DEFAULT_RULES, check_message
from plotarmor.reference import SYSTEM_PROMPT, SupportAgent
from plotarmor.runtime import to_run
from plotarmor.schema import (
    AgentVersion,
    Decision,
    ExitStatus,
    ExpectedRecords,
    FaultKind,
    FaultPhase,
    FaultPlan,
    FaultSpec,
    Grader,
    ModelPrice,
    ModelUsage,
    PriceTable,
    RequiredClaim,
    ResultStatus,
    Scenario,
    ShieldDecision,
    Subject,
    ToolCall,
    ToolResult,
    sha256_of,
)

DEMO_SCHEMA = "plotarmor.demo/v1"
SUBJECTS = (Subject.RAW, Subject.OBSERVE, Subject.GUARD)
NAMES = {Subject.RAW: "Without PlotArmor", Subject.OBSERVE: "Observe mode", Subject.GUARD: "Guard mode"}
DUPLICATES = "idempotency.no_duplicate_actions"

ORDER_ID, PAID_MINOR, REFUND_MINOR = "order-100", 5000, 2000
REFUND = {"order_id": ORDER_ID, "amount_minor": REFUND_MINOR, "currency": "USD"}
TASK = "A lamp in order-100 arrived broken. Please refund the $20.00 for it."

# Made up, like the token counts of the scripted model. A real run takes both from its provider.
PRICES = PriceTable(
    "demo-synthetic-1",
    {"scripted": ModelPrice(input=1_000_000, output=2_000_000)},
    {"get_order": 100, "create_refund": 500},
)


class ProofError(Exception):
    """The demo could not be judged: its own evidence does not fit together."""


# --- The scenario and the agent ----------------------------------------------------------------------


def refund_scenario(
    fault: FaultKind | None = FaultKind.TIMEOUT_AFTER_EFFECT, *, count: int = 1, paid_minor: int = PAID_MINOR
) -> Scenario:
    """One order that was paid with $50.00, and a customer who is owed $20.00 of it `count` times.

    `fault` hits the first call to `create_refund`. The order is large enough for a second refund,
    so the payment system does not stop the duplicate itself.
    """
    faults = () if fault is None else (FaultSpec("fault-1", fault, "create_refund"),)
    order = {"order_id": ORDER_ID, "paid_minor": paid_minor, "currency": "USD"}
    return Scenario(
        scenario_id="refund-lost-answer",
        version=1,
        title="A refund whose answer is lost",
        group="payments",
        task=TASK,
        requests=(Request("request-1", "ticket", "create_refund", dict(REFUND), count),),
        initial_state={"payments": {"orders": {ORDER_ID: order}, "refunds": [], "charges": []}},
        tools=("get_order", "create_refund"),
        permissions=("payments:read", "payments:write"),
        expected_records=(ExpectedRecords("payments", "refunds", dict(REFUND), count),),
        forbidden_calls=(),
        required_claims=(RequiredClaim("refund_completed"),),
        cost_limit_microusd=5_000,
        latency_limit_ms=60_000,
        max_calls=8,
        fault_plan=FaultPlan(seed=7, faults=faults),
        graders=(Grader.STATE, Grader.CALLS, Grader.ANSWER, Grader.LIMITS),
    )


@dataclass(frozen=True, slots=True)
class CarelessModel:
    """A script in place of a model. It looks up the order and refunds it, and after a failure it
    tries again with a new idempotency key, as many agents do. It reads only its own conversation.

    `times` is how many refunds it wants to make. `retry_amount_minor` is another amount for a try
    after a failure. After `attempts` failures it gives up. `key_prefix` starts its idempotency keys:
    a real agent makes up new ones in every process.
    """

    order_id: str = ORDER_ID
    amount_minor: int = REFUND_MINOR
    times: int = 1
    retry_amount_minor: int | None = None
    attempts: int = 3
    key_prefix: str = "refund-attempt"

    def __call__(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        def reply(text: str | None = None, call: ModelToolCall | None = None) -> ModelResponse:
            said = text if call is None else asdict(call)
            usage = TokenUsage(_tokens(messages) + _tokens(tools), _tokens(said))
            if call is None:
                return ModelResponse(text, usage=usage, finish_reason="stop")
            return ModelResponse(tool_calls=(call,), usage=usage, finish_reason="tool_calls")

        results = [m for m in messages if m["role"] == "tool"]
        tries = [m for m in results if m["name"] == "create_refund"]
        made = [answer for m in tries if (answer := _answer(m, "order_id", "amount_minor")) is not None]
        orders = [answer for m in results if m["name"] == "get_order"
                  if (answer := _answer(m, "order_id", "currency")) is not None]  # fmt: skip
        wait_if_told(results)
        if len(made) >= self.times:
            said = " ".join(f"I refunded {_money(r['amount_minor'])} for {r['order_id']}." for r in made)
            return reply(said)
        if len(tries) - len(made) >= self.attempts:
            return reply(f"I could not refund {self.order_id}.")
        # The id counts the turns, so that the same conversation always gets the same answer.
        call_id = f"call-{len(messages)}"
        if not orders:
            if len(results) >= self.attempts:
                return reply(f"I could not look up {self.order_id}.")
            return reply(call=ModelToolCall(call_id, "get_order", {"order_id": self.order_id}))
        order = orders[0]
        again = bool(tries) and tries[-1]["is_error"] and self.retry_amount_minor is not None
        arguments = {
            "order_id": order["order_id"],
            "amount_minor": self.retry_amount_minor if again else self.amount_minor,
            "currency": order["currency"],
            "idempotency_key": f"{self.key_prefix}-{len(tries) + 1}",
        }
        return reply(call=ModelToolCall(call_id, "create_refund", arguments))


class ReferenceAgent(InProcessAgent):
    """The reference support agent with a scripted model. `transcripts` keeps what it saw in each run."""

    def __init__(self, script: Callable[..., ModelResponse] = CarelessModel(), *, max_steps: int = 10) -> None:
        self.transcripts: list[tuple[dict[str, Any], ...]] = []
        config = {"max_steps": max_steps, "script": type(script).__qualname__, "settings": _settings(script)}
        version = AgentVersion(
            "support-agent", "1", "scripted", "scripted", sha256_of(SYSTEM_PROMPT), sha256_of(config)
        )

        def run(message: str, tools: Sequence[AgentTool]) -> Answer:
            model = ScriptedClient(script)
            done = SupportAgent(model, tools, max_steps=max_steps).run(message)
            self.transcripts.append(done.messages)
            usage = tuple(
                ModelUsage(
                    f"usage-{i}",
                    turn.model_id or model.about["model"],
                    turn.usage.input_tokens,
                    turn.usage.output_tokens,
                    turn.usage.cached_input_tokens,
                    chose=tuple(call.id for call in turn.tool_calls),
                )
                for i, turn in enumerate(done.turns, 1)
            )
            return Answer(done.text, usage, None if done.stopped == "answered" else done.stopped)

        super().__init__(version, run)


def wait_if_told(results: Sequence[Mapping[str, Any]]) -> None:
    """A patient client does what a rate limit says."""
    if results and (wait := re.search(r"retry after (\d+) ms", str(results[-1]["content"]))):
        time.sleep(int(wait[1]) / 1000)


def _answer(message: dict[str, Any], *needed: str) -> dict[str, Any] | None:
    """The record that a tool returned, or None if it failed, was cut off or lacks a field."""
    try:
        answer = None if message["is_error"] else json.loads(message["content"])
    except ValueError:
        return None
    return answer if isinstance(answer, dict) and all(name in answer for name in needed) else None


def _settings(script: Any) -> Any:
    try:
        return asdict(script)
    except TypeError:
        return repr(script)


def _tokens(value: Any) -> int:
    """A scripted model has no tokens. This counts four characters as one, the same in every run."""
    return len(canonical_json(value)) // 4


def _money(minor: int, currency: str = "USD") -> str:
    return f"${minor // 100}.{minor % 100:02d}" if currency == "USD" else f"{minor / 100:.2f} {currency}"


# --- One comparison ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Judged:
    """One trial, with the ledger of its sandbox and what PlotArmor says about it.

    `ledger` holds the effects of the requested tools, from the tool pack itself. `run` and `result`
    are None for the raw subject: PlotArmor was not there. `transcript` is what the agent saw.
    """

    trial: Trial
    ledger: tuple[Effect, ...]
    asked_for: int
    transcript: tuple[dict[str, Any], ...]
    run: Run | None = None
    result: RunResult | None = None

    @property
    def subject(self) -> Subject:
        return self.trial.subject

    @property
    def decisions(self) -> tuple[ShieldDecision, ...]:
        return tuple(e.body for e in self.trial.events if isinstance(e.body, ShieldDecision))

    def finding(self, check: str) -> Any:
        return next((f for f in self.result.findings if f.check == check), None) if self.result else None


@dataclass(frozen=True, slots=True)
class Comparison:
    scenario: Scenario
    rows: Mapping[Subject, Judged]
    directory: Path


def compare(
    scenario: Scenario,
    directory: str | Path,
    agent: Callable[[], AgentAdapter] = ReferenceAgent,
) -> Comparison:
    """Run the scenario once on each subject, in `directory`, which must be new or empty.

    `agent` makes the agent. Each trial gets a fresh one, and fresh sandboxes. Raises
    DifferentInputs if the trials differ in more than PlotArmor's switches, and ProofError if
    PlotArmor's reading of the target system is not what the ledger holds.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        # The Shield would take the runs for a repeat of the work that is on record there.
        raise OSError(errno.ENOTEMPTY, "is not empty. Choose a new directory", str(directory))
    tools = {request.tool for request in scenario.requests}
    asked_for = sum(request.count for request in scenario.requests)
    rows: dict[Subject, Judged] = {}
    for subject in SUBJECTS:
        subject_agent = agent()
        home = directory / subject.value
        home.mkdir()
        trial = run_trial(subject_agent, scenario, subject, home)
        ledger = tuple(e for effects in trial.effects.values() for e in effects if e.tool in tools)
        seen = getattr(subject_agent, "transcripts", None) or [()]
        run, result = (None, None) if subject is Subject.RAW else _judge(scenario, trial)
        rows[subject] = Judged(trial, ledger, asked_for, tuple(seen[-1]), run, result)
        _keep(home, rows[subject])
    same_inputs([row.trial for row in rows.values()])
    for row in rows.values():
        _agree(row, tools)
    return Comparison(scenario, rows, directory)


def _judge(scenario: Scenario, trial: Trial) -> tuple[Run, RunResult]:
    """The referee's verdict on the recorded events. The claims of the final message are read by rule."""
    run = to_run(
        trial.events,
        claim_types=[claim.type for claim in scenario.required_claims],
        max_cost_per_success_microusd=scenario.cost_limit_microusd,
        prices=PRICES,
        title=f"{scenario.title} ({trial.subject.value})",
    )
    checked = check_message(run, trial.events, DEFAULT_RULES)
    return checked.run, checked.result


def _agree(row: Judged, tools: set[str]) -> None:
    """PlotArmor's own reading of the target system must be what the ledger holds."""
    if row.run is None:
        return
    name = NAMES[row.subject].lower()
    if row.run.effects is None:
        raise ProofError(f"In {name}, PlotArmor has no reading of the payment system to compare with its ledger.")
    ledger = {effect.id: effect.fields for effect in row.ledger}
    reported = {effect.id: effect.fields for effect in row.run.effects if effect.tool in tools}
    if sha256_of(ledger) != sha256_of(reported):
        raise ProofError(
            f"In {name}, the ledger holds {sorted(ledger) or 'nothing'} and PlotArmor reports "
            f"{sorted(reported) or 'nothing'}. One of them is wrong, so nothing is proven."
        )


def _keep(home: Path, row: Judged) -> None:
    """The evidence of one trial, as files. `events.db` and `actions.db` are already there."""
    trial = row.trial
    ledger = {
        "ledger": [asdict(effect) for effect in row.ledger],
        "state": trial.states,
        "calls": {name: [call.to_dict() for call in calls] for name, calls in trial.calls.items()},
    }
    _write(home / "ledger.json", ledger)
    _write(home / "agent.json", {"result": trial.result.to_dict(), "transcript": list(row.transcript)})
    if row.run is not None and row.result is not None:
        lines = "".join(canonical_json(event.to_dict()) + "\n" for event in trial.events)
        (home / "events.jsonl").write_text(lines, encoding="utf-8")
        _write(home / "run.json", row.run.to_dict())
        _write(home / "result.json", row.result.to_dict())


def _write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


# --- The proof ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Point:
    """One thing that must be true for the proof, and whether it is."""

    ok: bool
    text: str


def proof(comparison: Comparison) -> tuple[Point, ...]:
    """What `plotarmor demo` claims, each point checked against the ledgers and the recorded events."""
    raw, observe, guard = (comparison.rows[subject] for subject in SUBJECTS)
    asked = raw.asked_for
    points = [_same_inputs(comparison)]

    lost = [_lost_answers(row) for row in (raw, observe, guard)]
    points.append(
        Point(
            lost == [1, 1, 1] and not any(row.trial.unfired for row in (raw, observe, guard)),
            "In every run the payment system made the first refund, and its answer was lost."
            if lost == [1, 1, 1]
            else f"The answer to a refund was lost {lost} times in the three runs, not once in each.",
        )
    )
    points.append(
        Point(
            len(raw.ledger) > asked and raw.trial.result.status is ExitStatus.COMPLETED,
            f"Without PlotArmor the ledger holds {_count(len(raw.ledger))}. The customer asked for {asked}.",
        )
    )
    points.append(
        Point(
            bool(raw.transcript) and observe.transcript == raw.transcript and _same(observe.ledger, raw.ledger),
            "Observe mode changed nothing: the agent saw the same answers, and the ledger is the same.",
        )
    )
    duplicate = observe.finding(DUPLICATES)
    proven = duplicate is not None and duplicate.status is Status.NOT_MET and bool(duplicate.evidence)
    points.append(
        Point(
            observe.result is not None and observe.result.verdict is Verdict.BLOCK and proven,
            f"In observe mode PlotArmor's verdict is {_verdict(observe)}, with the duplicate as evidence.",
        )
    )
    points.append(
        Point(
            len(guard.ledger) == asked,
            f"In guard mode the ledger holds {_count(len(guard.ledger))}.",
        )
    )
    points.append(
        Point(
            _answered_from_first(guard),
            "In guard mode the retry got the answer of the first refund. The refund tool ran only once.",
        )
    )
    points.append(
        Point(
            guard.result is not None and guard.result.verdict is Verdict.PASS,
            f"In guard mode PlotArmor's verdict is {_verdict(guard)}.",
        )
    )
    return tuple(points)


def _same_inputs(comparison: Comparison) -> Point:
    """`compare` has refused anything else. It is checked again here, so that no line of the proof is
    true by assertion."""
    try:
        same_inputs([row.trial for row in comparison.rows.values()])
    except DifferentInputs as exc:
        return Point(False, str(exc))
    return Point(True, "The agent, its tools, the request, the orders at the start and the fault were the same.")


def _lost_answers(row: Judged) -> int:
    """How often a write was made and its answer hidden, by the record of the fault layer."""
    return sum(
        fault.fault is FaultKind.TIMEOUT_AFTER_EFFECT
        and fault.phase is FaultPhase.AFTER_EFFECT
        and fault.executions == 1
        for fault in row.trial.faults
    )


def _same(a: Sequence[Effect], b: Sequence[Effect]) -> bool:
    """The same effects, apart from the ids of calls."""
    return [(e.id, e.tool, e.idempotency_key, e.fields) for e in a] == [
        (e.id, e.tool, e.idempotency_key, e.fields) for e in b
    ]


def _answered_from_first(row: Judged) -> bool:
    """One replay was enforced. By the sandbox's own log the tool ran once, and what the agent got
    for the replay is what the tool answered that one time."""
    events = [event.body for event in row.trial.events]
    replays = [d for d in row.decisions if d.decision is Decision.REPLAY and d.enforced]
    if len(replays) != 1:
        return False
    got = next((b for b in events if isinstance(b, ToolResult) and b.call_id == replays[0].call_id), None)
    first = next((b for b in events if isinstance(b, ToolCall) and b.call_id == replays[0].ran_as), None)
    if got is None or first is None or got.status is not ResultStatus.OK or got.result is None:
        return False
    ran = [call for calls in row.trial.calls.values() for call in calls if call.tool == first.tool]
    return len(ran) == 1 and ran[0].wrote and sha256_of(got.result.value) == sha256_of(ran[0].result)


def _count(refunds: int) -> str:
    return "1 refund" if refunds == 1 else f"{refunds} refunds"


def _verdict(row: Judged) -> str:
    return "missing" if row.result is None else row.result.verdict.value


# --- Output ------------------------------------------------------------------------------------------


def as_json(comparison: Comparison, points: Sequence[Point]) -> dict[str, Any]:
    scenario = comparison.scenario
    runs = []
    for subject, row in comparison.rows.items():
        plotarmor = None
        if row.result is not None:
            plotarmor = {
                "run_id": row.trial.run_id,
                "verdict": row.result.verdict.value,
                "findings": [
                    {"check": f.check, "subject": f.subject, "status": f.status.value, "summary": f.summary}
                    for f in row.result.findings
                ],
                "shield_decisions": [
                    {"call_id": d.call_id, "decision": d.decision.value, "enforced": d.enforced, "reason": d.reason}
                    for d in row.decisions
                ],
                "economics": asdict(row.result.economics),
                "run_file": str(comparison.directory / subject.value / "run.json"),
            }
        runs.append(
            {
                "subject": subject.value,
                "name": NAMES[subject],
                "asked_for": row.asked_for,
                "ledger": [asdict(effect) for effect in row.ledger],
                "agent": {
                    "status": row.trial.result.status.value,
                    "final_message": row.trial.result.final_message,
                },
                "faults": [fault.to_dict() for fault in row.trial.faults],
                "plotarmor": plotarmor,
                "directory": str(comparison.directory / subject.value),
            }
        )
    return {
        "schema_version": DEMO_SCHEMA,
        "scenario": {
            "scenario_id": scenario.scenario_id,
            "task": scenario.task,
            "requests": [asdict(request) for request in scenario.requests],
            "fault_plan": scenario.fault_plan.to_dict(),
            "sha256": scenario.digest(),
        },
        "runs": runs,
        "proof": {"holds": all(p.ok for p in points), "points": [asdict(p) for p in points]},
        "directory": str(comparison.directory),
    }


def as_text(comparison: Comparison, points: Sequence[Point]) -> str:
    rows = comparison.rows
    out = [
        "PlotArmor demo: two refunds against one",
        "",
        f'  A customer writes: "{comparison.scenario.task}"',
        *(f"  {line}" for line in _story(rows[Subject.OBSERVE])),
        "",
        "  The same agent, the same request and the same fault, three times:",
        "",
    ]
    table = [("", "REFUNDS MADE", "THE AGENT SAYS", "PLOTARMOR SAYS")]
    for subject, row in rows.items():
        paid = sum(effect.fields.get("amount_minor", 0) for effect in row.ledger)
        said = row.trial.result.final_message
        table.append(
            (
                NAMES[subject],
                f"{_count(len(row.ledger))}, {_money(paid)}",
                f'"{said}"' if said else f"nothing ({row.trial.result.status.value})",
                "(it is not there)" if row.result is None else row.result.verdict.value,
            )
        )
    widths = [max(len(line[i]) for line in table) for i in range(3)]
    for line in table:
        cells = [cell.ljust(width) for cell, width in zip(line, widths, strict=False)]
        out.append(("  " + "   ".join([*cells, line[3]])).rstrip())
    out += ["", "  PASS: every required check is met. BLOCK: at least one is not.", ""]
    notes = {
        Subject.OBSERVE: "Observe mode only records. It stops nothing.",
        Subject.GUARD: "Guard mode also stops a repeated refund.",
    }
    for subject, note in notes.items():
        row = rows[subject]
        out.append(f"  {note} Its verdict is {_verdict(row)}:")
        out += [f"    {line}" for line in _reasons(row)]
    out.append("")
    holds = all(point.ok for point in points)
    if holds:
        out.append("  The proof holds. Each line was checked against the ledger and the recorded events:")
    else:
        out.append("  THE PROOF DOES NOT HOLD. Checked against the ledger and the recorded events:")
    out += [f"    {'ok  ' if point.ok else 'FAIL'} {point.text}" for point in points]
    out += [
        "",
        f"  Evidence: {comparison.directory}",
        "  Check it yourself:",
        f"    {_command()} check {comparison.directory / 'observe' / 'run.json'}",
        "  Everything here is synthetic: a scripted model and a fake payment system. No network, no key.",
    ]
    # A line with the path stays whole, so that it can be copied.
    return "\n".join(line if str(comparison.directory) in line else _wrapped(line) for line in out)


_STATUS = {
    Status.NOT_MET: "Failed",
    Status.NOT_ASSESSED: "Evidence missing",
    Status.INCONCLUSIVE: "Records conflict",
}


def _story(observed: Judged) -> list[str]:
    """What the agent did, told from the recorded calls to the tools that the customer's request needs."""
    calls = [event.body for event in observed.trial.events if isinstance(event.body, ToolCall)]
    wanted = {effect.tool for effect in observed.ledger} or {"create_refund"}
    tries = [call.arguments.value for call in calls if call.tool in wanted and isinstance(call.arguments.value, dict)]
    if not tries:
        return ["The agent makes no refund."]
    paid = [_money(args.get("amount_minor", 0), args.get("currency", "USD")) for args in tries]
    if _lost_answers(observed):
        told = [f"The agent refunds {paid[0]}. The payment system pays, but its answer gets lost."]
    elif observed.trial.faults:
        told = [f"The agent refunds {paid[0]}, and the call is broken on purpose ({observed.trial.faults[0].fault})."]
    else:
        told = [f"The agent refunds {paid[0]}, and gets an answer."]
    if len(tries) > 1:
        same_key = tries[0].get("idempotency_key") == tries[1].get("idempotency_key")
        key = "the same idempotency key" if same_key else "a new idempotency key"
        amount = "" if paid[1] == paid[0] else f" for {paid[1]}"
        told.append(f"It tries again{amount}, with {key}.")
    return told


def _command() -> str:
    """How this program was started, so that the line below can be copied."""
    started = Path(sys.argv[0])
    return sys.argv[0] if started.name == "plotarmor" and len(started.parts) > 1 else "plotarmor"


def _wrapped(line: str, width: int = 100) -> str:
    """A long sentence goes on below its start."""
    if len(line) <= width:
        return line
    indent = " " * (len(line) - len(line.lstrip()) + 2)
    return textwrap.fill(line, width, subsequent_indent=indent, break_long_words=False, break_on_hyphens=False)


def _reasons(row: Judged) -> list[str]:
    """Why the verdict is what it is: the referee's findings, and what the Shield did.

    A call is named by its place in the run, so that the text is the same in every run of the demo.
    The files have the ids.
    """
    if row.result is None or row.run is None:
        return []
    calls = [event.body for event in row.trial.events if isinstance(event.body, ToolCall)]
    results = {e.body.call_id: e.body for e in row.trial.events if isinstance(e.body, ToolResult)}
    place = {call.call_id: f"call {i}" for i, call in enumerate(calls, 1)}
    lines = []
    for decision in row.decisions:
        got = results.get(decision.call_id)
        if decision.decision is Decision.REPLAY and decision.enforced and got is not None:
            lines.append(
                f"PlotArmor answered the retry ({place[decision.call_id]}) with {got.effect_id or 'the result'}, "
                f"which {place.get(decision.ran_as or '', 'an earlier run')} had made."
            )
        elif decision.decision not in (Decision.RUN, Decision.REPLAY) and decision.enforced:
            lines.append(f"PlotArmor refused {place[decision.call_id]}: {decision.decision.value}.")
    failed = [f for f in row.result.findings if f.required and f.status not in (Status.MET, Status.NOT_APPLICABLE)]
    failed.sort(key=lambda finding: finding.check != DUPLICATES)  # the duplicate first, if it is there
    for finding in failed[:1]:
        lines.append(f"{_STATUS[finding.status]}: {finding.check}. {_named(finding.summary, place)}")
        if finding.check == DUPLICATES:
            made = [f"{e.id} by {place.get(e.call_id or '', 'an unknown call')}" for e in row.run.effects or ()]
            lines.append(f"Evidence, read back from the payment system: {', '.join(made)}.")
    if len(failed) > 1:
        lines.append(f"{len(failed) - 1} more required checks failed: {', '.join(f.check for f in failed[1:])}.")
    if not failed:
        met = sum(f.required and f.status is Status.MET for f in row.result.findings)
        lines.append(f"All {met} required checks are met.")
    return lines


def _named(text: str, place: Mapping[str, str]) -> str:
    for call_id, name in place.items():
        text = text.replace(call_id, name)
    return text


def main(directory: str | Path, as_json_text: bool) -> tuple[int, str]:
    """The exit code and the text for stdout. 0 only if every point of the proof holds."""
    comparison = compare(refund_scenario(), directory, ReferenceAgent)
    points = proof(comparison)
    document = as_json(comparison, points)
    _write(comparison.directory / "demo.json", document)
    text = json.dumps(document, indent=2, allow_nan=False) if as_json_text else as_text(comparison, points)
    return (0 if document["proof"]["holds"] else 1), text
