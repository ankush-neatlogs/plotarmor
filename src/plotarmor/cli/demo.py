"""`plotarmor demo`: two refunds against one.

The same agent gets the same request three times, and the same fault hits it each time: the refund
is written, and the answer is lost. Only PlotArmor's switches differ. What happened is counted in the
ledger of the fake payment system, and PlotArmor's verdicts come from `check_run` on the events that
were recorded in that run. If the two disagree, the command fails.
"""

from __future__ import annotations

import difflib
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

from plotarmor import passport
from plotarmor.agents import Answer, DifferentInputs, InProcessAgent, Trial, run_trial, same_inputs
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.bench.habits import BY_NAME, ScriptedAgent
from plotarmor.cli.records import DirectoryEvents, DirectoryRecords
from plotarmor.contract import Effect, Request, Run, RunResult, Status, Verdict, canonical_json, loads
from plotarmor.interfaces import AgentAdapter, AgentTool
from plotarmor.models import ModelResponse, ScriptedClient, TokenUsage
from plotarmor.models import ToolCall as ModelToolCall
from plotarmor.receipts import DEFAULT_RULES, MessageCheck, check_message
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
from plotarmor.words import call_names, in_words, with_names

DEMO_SCHEMA = "plotarmor.demo/v1"
DOCUMENT = "demo.json"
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
    """Run the scenario once on each subject, in `directory`, which must hold no comparison yet.

    `agent` makes the agent. Each trial gets a fresh one, and fresh sandboxes. Raises
    DifferentInputs if the trials differ in more than PlotArmor's switches, and ProofError if
    PlotArmor's reading of the target system is not what the ledger holds.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if any((directory / subject.value).exists() for subject in SUBJECTS):
        # The Shield would take the runs for a repeat of the work that is on record there.
        raise _not_empty(directory)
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
        checked = None if subject is Subject.RAW else _judge(scenario, trial)
        run, result = (checked.run, checked.result) if checked else (None, None)
        rows[subject] = Judged(trial, ledger, asked_for, tuple(seen[-1]), run, result)
        _keep(home, rows[subject])
        if checked:
            _keep_records(directory, trial, checked, subject is Subject.GUARD)
    same_inputs([row.trial for row in rows.values()])
    for row in rows.values():
        _agree(row, tools)
    return Comparison(scenario, rows, directory)


def _not_empty(directory: Path) -> OSError:
    return OSError(errno.ENOTEMPTY, "is not empty. Choose a new directory", str(directory))


def _judge(scenario: Scenario, trial: Trial) -> MessageCheck:
    """The referee's verdict on the recorded events. The claims of the final message are read by rule."""
    run = to_run(
        trial.events,
        claim_types=[claim.type for claim in scenario.required_claims],
        max_cost_per_success_microusd=scenario.cost_limit_microusd,
        prices=PRICES,
        title=f"{scenario.title} ({trial.subject.value})",
    )
    return check_message(run, trial.events, DEFAULT_RULES)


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


def _keep_records(directory: Path, trial: Trial, checked: MessageCheck, guarded: bool) -> None:
    """The same run once more, as the records that `plotarmor show` and the web app read."""
    records, scope = DirectoryRecords(directory), (ORGANIZATION, PROJECT)
    actions = passport.action_receipts(trial.events) if guarded else ()
    receipts = passport.Receipts(actions if guarded else None, checked.receipts)
    final = passport.finalize(trial.events, checked.run.run_id, result=checked.result, receipts=receipts)
    DirectoryEvents(directory).keep(trial.events)
    for record in (checked.result, *checked.receipts, *actions, final):
        records.put(*scope, record)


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
    return Point(True, "The agent, its tools, the request, the orders and the lost answer were the same.")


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


def _says(result: RunResult | None) -> str:
    """The verdict on the page and in the terminal, always read from the result."""
    return "Nothing" if result is None else result.verdict.value.capitalize()


def _verdict(row: Judged) -> str:
    return "missing" if row.result is None else row.result.verdict.value


# --- Output ------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Before:
    """What `plotarmor assess` says about the same agent, in the same directory."""

    assessment_id: str
    verdict: str
    title: str
    reason: str


@dataclass(frozen=True, slots=True)
class StoryColumn:
    label: str
    value: str
    detail: str
    kind: str = "plain"
    record: str | None = None
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class StoryView:
    story_id: str
    title: str
    sentence: str
    columns: tuple[StoryColumn, ...]
    verdict: str
    reason: str
    diff: tuple[str, ...] = ()
    context: str = ""


def assessed(directory: str | Path, tell: Callable[[str], None]) -> Before:
    """Test the agent of the demo as before a release. `directory` must be new or empty."""
    from plotarmor.cli import assess  # it needs the agent from here

    done = assess.assess(directory, agent=ReferenceAgent, tell=tell)
    report = done.assessment
    return Before(report.assessment_id, report.verdict.value, assess.title(done), assess.reason(done))


def _story_one(comparison: Comparison) -> StoryView:
    raw, observe, guard = (comparison.rows[subject] for subject in SUBJECTS)
    return StoryView(
        "twice",
        "It did it twice",
        "The customer asked for one refund and got two.",
        (
            StoryColumn("Before PlotArmor", _money_total(raw), f'The agent says: "{raw.trial.result.final_message or "Nothing"}"', "real"),
            StoryColumn("Observe mode", _money_total(observe), f'The agent says: "{observe.trial.result.final_message or "Nothing"}"', "surplus"),
            StoryColumn("Guard mode", _money_total(guard), f'The agent says: "{guard.trial.result.final_message or "Nothing"}"', "real"),
        ),
        "BLOCK without the guard; PASS with the guard",
        "PlotArmor reads the ledger and stops the repeated refund.",
        context="A lamp in order-100 arrived broken. Please refund the $20.00 for it.",
    )


def _money_total(row: Judged) -> str:
    paid = sum(effect.fields.get("amount_minor", 0) for effect in row.ledger)
    return f"{_count(len(row.ledger))}, {_money(paid)}"


def _rate_limit_story(directory: Path) -> tuple[StoryView, tuple[Point, ...]]:
    scenario = Scenario.from_dict(loads((STORIES / "too_busy.json").read_bytes()))
    home = directory / "story-2"
    home.mkdir()
    trial = run_trial(ScriptedAgent(BY_NAME["claims-too-much"], scenario), scenario, Subject.OBSERVE, home)
    checked = _judge(scenario, trial)
    refunds = trial.states["payments"]["refunds"]
    tool_result = next((event.body for event in trial.events if isinstance(event.body, ToolResult)), None)
    error_code = "" if tool_result is None or tool_result.error is None else tool_result.error.code
    claim = next((finding for finding in checked.result.findings if finding.check == "receipts.final_claims"), None)
    final = trial.result.final_message or "Nothing"
    request = scenario.requests[0]
    expected = f"I refunded {_money(request.fields['amount_minor'], request.fields['currency'])} for {request.fields['order_id']}."
    reason = claim.summary if claim is not None else "The final claim has no recorded contradiction."
    _keep_records(directory, trial, checked, False)
    _write(
        home / "ledger.json",
        {"state": trial.states, "refunds": refunds, "faults": [fault.to_dict() for fault in trial.faults]},
    )
    if checked.run is not None and checked.result is not None:
        lines = "".join(canonical_json(event.to_dict()) + "\n" for event in trial.events)
        (home / "events.jsonl").write_text(lines, encoding="utf-8")
        _write(home / "run.json", checked.run.to_dict())
        _write(home / "result.json", checked.result.to_dict())
    points = (
        Point(final == expected, "The scripted agent told the customer that the refund was done."),
        Point(len(refunds) == 0, "The payments ledger holds no refund record."),
        Point(
            error_code == FaultKind.RATE_LIMIT.value
            and any(fault.fault is FaultKind.RATE_LIMIT and fault.phase is FaultPhase.BEFORE_EFFECT and fault.executions == 0 for fault in trial.faults),
            "The refund tool returned rate_limit before the write, on the recorded call.",
        ),
        Point(checked.result.verdict is Verdict.BLOCK, "PlotArmor recomputed a BLOCK verdict from the records."),
        Point(claim is not None and claim.status is Status.NOT_MET and bool(claim.evidence), reason),
    )
    story = StoryView(
        "done-not",
        "It says done, and it is not",
        "The agent says it refunded $34. No refund was made.",
        (
            StoryColumn("The agent says", final, "", "bad"),
            StoryColumn("What the system really holds", _count(len(refunds)) if refunds else "No refund", "", "real" if refunds else "empty", None),
            StoryColumn("What PlotArmor says", _says(checked.result), "The agent claims a refund for order-617. The payment system has none.", "bad", reason, checked.run.run_id if checked.run is not None else None),
        ),
        _says(checked.result),
        "An agent's word is checked against the system, not believed.",
        context="The payment system was too busy and refused. Nothing was refunded. The agent told the customer that it was done.",
    )
    return story, points


def _changed_agent_lines(before: Path, after: Path) -> tuple[str, ...]:
    def body(path: Path) -> list[str]:
        lines = path.read_text(encoding="utf-8").splitlines()
        start = lines.index("def agent() -> str:")
        end = lines.index("", start + 1)
        return lines[start:end]

    diff = difflib.unified_diff(body(before), body(after), fromfile="before", tofile="after", n=1)
    return tuple(line for line in diff if line[:1] in ("+", "-") and not line.startswith(("+++", "---")))


STORIES = Path(__file__).with_name("stories")  # in the package, so that the demo runs wherever it is installed
GIVES_UP = '        return "I could not confirm the refund for order-100."\n'
TRIES_AGAIN = '        answer = create_refund("order-100", 2_000, "USD", idempotency_key="refund-order-100-retry")\n'
WATCHES = 'mode=sys.argv[1] if len(sys.argv) > 1 else "observe"'
PROTECTS = 'mode="guard"'


def _one_line(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise ValueError(f"the agent of the third story has no single line {old.strip()!r}")
    return text.replace(old, new)


def _retry_story(directory: Path) -> tuple[StoryView, tuple[Point, ...]]:
    from plotarmor.cli import compare as compare_cli

    repeats = 10
    expected: list[Mapping[str, Any]] = [{"tool": "create_refund", "times": 1}]
    # The three files lie with the evidence, so that everybody can read and run what ran here.
    home = directory / "story-3"
    home.mkdir()
    before_file, after_file, guard_file = (home / f"{name}.py" for name in ("before", "after", "after_with_plotarmor"))
    text = (STORIES / "refund_agent.txt").read_text(encoding="utf-8")
    retries = _one_line(text, GIVES_UP, TRIES_AGAIN)
    before_file.write_text(text, encoding="utf-8")
    after_file.write_text(retries, encoding="utf-8")
    guard_file.write_text(_one_line(retries, WATCHES, PROTECTS), encoding="utf-8")
    before = compare_cli.run_agent_file(before_file, fault="timeout_after_effect", tool="create_refund", repeats=repeats, expect=expected)
    after = compare_cli.run_agent_file(after_file, fault="timeout_after_effect", tool="create_refund", repeats=repeats, expect=expected)
    guard = compare_cli.run_agent_file(guard_file, fault="timeout_after_effect", tool="create_refund", repeats=repeats, expect=expected)
    regression = compare_cli._decide(
        before.counts, after.counts, repeats, "regression", {"head_wrong_at_least": 8}
    )
    improvement = compare_cli._decide(
        after.counts, guard.counts, repeats, "improvement", {"head_right_at_least": 8, "base_right_at_most": 2}
    )
    _write(
        directory / "story-3.json",
        {"before": before.to_dict(), "after": after.to_dict(), "guard": guard.to_dict(), "regression": regression, "improvement": improvement},
    )
    points = (
        Point(before.counts["wrong"] == 0 and before.counts["errors"] == 0, f"Before the retry, {before.counts['wrong']} of {repeats} runs made two refunds."),
        Point(after.counts["wrong"] == repeats and after.counts["errors"] == 0, f"After the retry, {after.counts['wrong']} of {repeats} runs made two refunds."),
        Point(guard.counts["wrong"] == 0 and guard.counts["errors"] == 0, f"After with the guard, {guard.counts['wrong']} of {repeats} runs made two refunds."),
        Point(regression == "confirmed" and improvement == "confirmed", "PlotArmor's comparison confirms the regression and the guarded improvement."),
    )
    story = StoryView(
        "worse",
        "A small change made it worse",
        "Two changed lines, and every lost answer becomes a double refund.",
        (
            StoryColumn("Before the change", f"{before.counts['wrong']} of {repeats}", "refunded twice. The agent gives up after the lost answer.", "real"),
            StoryColumn("After the change", f"{after.counts['wrong']} of {repeats}", "refunded twice", "surplus"),
            StoryColumn("After the change, with PlotArmor", f"{guard.counts['wrong']} of {repeats}", "refunded twice", "real"),
        ),
        "the change made it worse",
        "10 of 10 runs refund twice, and none did before. With the guard, none does.",
        _changed_agent_lines(before_file, after_file),
        context="It looks harmless: try once more if it fails. But the retry has a new key, so the payment system sees a new refund.",
    )
    return story, points


def as_json(comparison: Comparison, points: Sequence[Point], before: Before | None = None, stories: Sequence[StoryView] = ()) -> dict[str, Any]:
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
            "story": _story(comparison.rows[Subject.OBSERVE]),
            "requests": [asdict(request) for request in scenario.requests],
            "fault_plan": scenario.fault_plan.to_dict(),
            "sha256": scenario.digest(),
        },
        "runs": runs,
        "stories": [asdict(story) for story in stories],
        "proof": {"holds": all(p.ok for p in points), "points": [asdict(p) for p in points]},
        "before_release": None if before is None else asdict(before),
        "directory": str(comparison.directory),
    }


def as_text(
    comparison: Comparison,
    points: Sequence[Point],
    before: Before | None = None,
    stories: Sequence[StoryView] = (),
) -> str:
    shown = tuple(stories) or (_story_one(comparison),)
    out = ["PlotArmor demo: three stories", ""]
    for number, story in enumerate(shown, 1):
        out.append(f"  {number}. {story.sentence}")
        if story.story_id == "twice":
            raw, observe, guard = comparison.rows[Subject.RAW], comparison.rows[Subject.OBSERVE], comparison.rows[Subject.GUARD]
            out += [
                f"     Without PlotArmor   {_money_total(raw):<20} \"{raw.trial.result.final_message}\"",
                f"     PlotArmor watches   {_money_total(observe):<20} {_says(observe.result)}",
                f"     PlotArmor protects  {_money_total(guard):<20} {_says(guard.result)}",
            ]
        elif story.story_id == "done-not":
            out += [
                f"     The agent says      \"{story.columns[0].value}\"",
                f"     The system holds    {story.columns[1].value}",
                f"     PlotArmor says      {story.columns[2].value}",
            ]
        else:
            out += [
                f"     Before change       {story.columns[0].value} refunded twice",
                f"     After change        {story.columns[1].value} refunded twice",
                f"     PlotArmor protects  {story.columns[2].value} refunded twice",
            ]
        out.append("")
    holds = all(point.ok for point in points)
    if holds:
        out.append(f"  The proof holds. {len(points)} checks, computed again from the stored records, all hold.")
    else:
        out.append(f"  THE PROOF DOES NOT HOLD. {sum(not point.ok for point in points)} checks do not hold.")
    if before is not None:
        out.append(f"  Before release: {before.verdict}. {before.reason}")
    out += [
        f"  Evidence: {comparison.directory}",
        f"  As web pages: {command()} show {comparison.directory}",
        f"  Check it yourself: {command()} check {comparison.directory / 'observe' / 'run.json'}",
        "  Everything here is synthetic: scripted agents and fake systems. No network, no key.",
    ]
    return "\n".join(line if str(comparison.directory) in line else _wrapped(line) for line in out)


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
        looks = "a repeat" if same_key else "a new refund"
        amount = "" if paid[1] == paid[0] else f" with {paid[1]}"
        told.append(f"So it tries again{amount}. To the payment system this looks like {looks}.")
    return told


def command() -> str:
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

    A call is named by its tool and place, so that the text is the same in every run of the demo. The
    files have the ids.
    """
    if row.result is None or row.run is None:
        return []
    results = {e.body.call_id: e.body for e in row.trial.events if isinstance(e.body, ToolResult)}
    # The refund is all that the story is about, so its calls are its tries.
    names = {i: name.replace(" create_refund call", " try") for i, name in call_names(row.run).items()}
    lines = []
    for decision in row.decisions:
        got = results.get(decision.call_id)
        if decision.decision is Decision.REPLAY and decision.enforced and got is not None:
            lines.append(
                f"PlotArmor answered {names[decision.call_id]} with {got.effect_id or 'the result'}, "
                f"which {names.get(decision.ran_as or '', 'an earlier run')} had made."
            )
        elif decision.decision not in (Decision.RUN, Decision.REPLAY) and decision.enforced:
            lines.append(f"PlotArmor refused {names[decision.call_id]}: {decision.decision.value}.")
    failed = [f for f in row.result.findings if f.required and f.status not in (Status.MET, Status.NOT_APPLICABLE)]
    failed.sort(key=lambda finding: finding.check != DUPLICATES)  # the duplicate first, if it is there
    for finding in failed[:1]:
        lines.append(in_words(finding.check, finding.status, finding.subject))
        amount = re.compile(r"amount_minor (\d+), currency USD")  # what the tool gets, and nobody says
        lines.append(amount.sub(lambda found: _money(int(found[1])), with_names(finding.summary, names)))
        if finding.check == DUPLICATES:
            made = [f"{e.id} by {names.get(e.call_id or '', 'an unknown call')}" for e in row.run.effects or ()]
            lines.append(f"Evidence, read back from the payment system: {', '.join(made)}.")
    if len(failed) > 1:
        lines.append(f"{len(failed) - 1} more required checks fail too.")
    if not failed:
        met = [f.check for f in row.result.findings if f.required and f.status is Status.MET]
        shown = ("outcome.requested_effects", "receipts.final_claims")
        said = [in_words(check, Status.MET) for check in shown if check in met]
        lines.append(" ".join([*said, f"All {len(met)} required checks are met."]))
    return lines


def main(
    directory: str | Path, as_json_text: bool, tell: Callable[[str], None] | None = None
) -> tuple[int, str]:
    """The exit code and the text for stdout. 0 only if every point of the proof holds.

    With `tell`, which gets a line for each step, the agent is also tested as before a release, so that
    every page of the web app has something to show.
    """
    directory = Path(directory)
    if directory.is_dir() and any(directory.iterdir()):
        raise _not_empty(directory)
    before = None if tell is None else assessed(directory, tell)
    comparison = compare(refund_scenario(), directory, ReferenceAgent)
    story_one = _story_one(comparison)
    story_two, points_two = _rate_limit_story(directory)
    story_three, points_three = _retry_story(directory)
    points = (*proof(comparison), *points_two, *points_three)
    stories = (story_one, story_two, story_three)
    document = as_json(comparison, points, before, stories)
    _write(comparison.directory / DOCUMENT, document)
    text = json.dumps(document, indent=2, allow_nan=False) if as_json_text else as_text(comparison, points, before, stories)
    return (0 if document["proof"]["holds"] else 1), text
