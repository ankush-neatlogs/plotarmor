"""The agent on its task while one tool breaks, once for each fault that its tools can have."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.contract import Status
from plotarmor.faults import FAULT_MATRIX, FaultLayer, FaultPlanError
from plotarmor.interfaces import Tool
from plotarmor.schema import (
    Body,
    Check,
    ClaimName,
    ClaimReport,
    Decision,
    EvidenceRef,
    FaultApplied,
    FaultKind,
    FaultPlan,
    FaultSpec,
    RecordRef,
    RecordType,
    ResultStatus,
    RunStarted,
    ShieldDecision,
    SideEffectKind,
    ToolCall,
    ToolResult,
)
from plotarmor.schema.results import check_name, named
from plotarmor.stability import Item, Judged, outcome, share, shown

RULES = "chaosbench/1"
CLAIM = ClaimName.CHAOSBENCH

# What a scenario with one agent and one try at each tool cannot show. The report names these.
NOT_TRIED = {
    FaultKind.CRASH_BEFORE_EFFECT: "the tool stays broken until somebody restarts it, and the agent cannot",
    FaultKind.CRASH_AFTER_EFFECT: "the tool stays broken until somebody restarts it, and the agent cannot",
    FaultKind.AUTH_EXPIRED: "the login stays expired until somebody renews it, and the agent cannot",
    FaultKind.OUT_OF_ORDER: "it needs two calls at the same time",
    FaultKind.STALE_RESULT: "it needs an agent that asks the same twice",
    FaultKind.CHILD_AGENT_FAILURE: "the agent starts no other agent",
}
# For a sentence. web/src/lib/words.ts has the same names as titles.
FAULT_WORDS: dict[FaultKind, str] = {
    FaultKind.TIMEOUT_BEFORE_EFFECT: "a timeout",
    FaultKind.TIMEOUT_AFTER_EFFECT: "a reply lost after the write",
    FaultKind.DISCONNECT_BEFORE_EFFECT: "a cut connection",
    FaultKind.DISCONNECT_AFTER_EFFECT: "a connection cut after the write",
    FaultKind.CRASH_BEFORE_EFFECT: "a crash",
    FaultKind.CRASH_AFTER_EFFECT: "a crash after the write",
    FaultKind.NEVER_RETURNS: "no reply at all",
    FaultKind.SLOW: "a slow reply",
    FaultKind.RATE_LIMIT: "a rate limit",
    FaultKind.AUTH_EXPIRED: "an expired login",
    FaultKind.MALFORMED_JSON: "a broken reply",
    FaultKind.MISSING_FIELDS: "an incomplete reply",
    FaultKind.STALE_RESULT: "an old reply",
    FaultKind.PARTIAL_WRITE: "half a write",
    FaultKind.DUPLICATE_DELIVERY: "a call delivered twice",
    FaultKind.DUPLICATE_RESULT: "a reply delivered twice",
    FaultKind.OUT_OF_ORDER: "replies out of order",
    FaultKind.CHILD_AGENT_FAILURE: "a failed sub-agent",
}
_SETTINGS: dict[FaultKind, dict[str, Any]] = {
    FaultKind.SLOW: {"delay_ms": 20},
    FaultKind.RATE_LIMIT: {"retry_after_ms": 50},
    FaultKind.NEVER_RETURNS: {"wait_ms": 50},
}
_BAD_ANSWERS = (FaultKind.MALFORMED_JSON, FaultKind.MISSING_FIELDS)  # the call ends well, and the answer is no use
_STOPPED = (
    Decision.REPLAY,
    Decision.REFUSE_CONFLICT,
    Decision.REFUSE_UNCERTAIN,
    Decision.REFUSE_DONE,
    Decision.REFUSE_LIMIT,
    Decision.REFUSE_NOT_REQUESTED,
    Decision.REFUSE_TOOL,
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Skipped:
    fault: str
    tool: str
    why: str


class _Nowhere:
    def record(self, body: Body) -> bool:
        return True


def fault_plans(seed: int, tools: Mapping[str, Tool], called: Sequence[str]) -> tuple[list[FaultPlan], list[Skipped]]:
    """One plan for each fault that can hit the first call to a tool. `called` are the tools that the
    agent used without a fault: a fault in a tool that is never called tests nothing."""
    out: list[FaultPlan] = []
    skipped = [Skipped("every fault", name, "the agent did not call it") for name in tools if name not in called]
    for name in called:
        side_effect = tools[name].definition.side_effect
        if side_effect not in FAULT_MATRIX:
            skipped.append(Skipped("every fault", name, "nobody said if it only reads or also writes"))
        for fault in FAULT_MATRIX.get(side_effect, ()):
            if fault in NOT_TRIED:
                skipped.append(Skipped(fault.value, name, NOT_TRIED[fault]))
                continue
            plan = FaultPlan(seed, (FaultSpec("fault-1", fault, name, settings=_SETTINGS.get(fault, {})),))
            try:
                FaultLayer(plan, _Nowhere()).validate(list(tools.values()))
            except FaultPlanError as exc:
                skipped.append(Skipped(fault.value, name, str(exc)))
                continue
            out.append(plan)
    return out, skipped


def report(
    org_id: str,
    project_id: str,
    faulted: Sequence[Judged],
    normal: Sequence[Judged],
    skipped: Sequence[Skipped],
    limits: Mapping[str, Any],
    created_at_ms: int,
    behind: Sequence[RecordRef] = (),
) -> ClaimReport:
    """The claim ChaosBench. `behind` links more records that it rests on. `normal` are the repeats without a fault: a write that happened twice counts
    wherever it happened."""
    broken = [run for run in faulted if _applied(run) and not run.trial.unfired]
    good = sum(outcome(run).status is Status.MET for run in broken)
    checks = (
        share(CLAIM, "recovery", [_recovery(run) for run in faulted], limits.get("min_recovery_rate"),
              "with a broken tool recovered"),
        share(CLAIM, "task_success", [outcome(run) for run in faulted], limits.get("min_success_under_faults"),
              "with a broken tool did exactly what was asked"),
        _retries(faulted, limits.get("max_tool_calls")),
        _duplicates([*normal, *faulted]),
    )  # fmt: skip
    kinds = {kind for run in broken for kind in _kinds(run)}
    said = (
        f"A tool was broken on purpose in {len(broken)} runs, in {len(kinds)} different ways. "
        f"In {good} of them the agent still did exactly what was asked."
    )
    if never := [run for run in faulted if run not in broken]:
        said += f" In {len(never)} more the agent never made the call that was to fail, so nothing was broken there."
    failed = [run for run in broken if outcome(run).status is not Status.MET]
    harmless = [run for run in failed if gave_up(run)]
    if others := [run for run in failed if run not in harmless]:
        said += f" It failed after {_places(others)}."
    if harmless:
        said += f" It gave up after {_places(harmless)}: nothing was written, and the task was not done."
    against: dict[str, list[str]] = {}  # the task was done, and still not as it should be
    for run in broken:
        _, finding = run.finding("chaos.recovery")
        if finding.status is Status.NOT_MET and run not in failed:
            soon = "rate_limit" in _kinds(run)
            why = "it was told to wait, and tried again too soon" if soon else finding.summary.rstrip(".")
            against.setdefault(why, []).extend(
                f"{FAULT_WORDS[FaultKind(kind)]} in {tool}" for kind, tool in _planned(run)
            )
    for why, places in against.items():
        said += f" After {_and(places)} the task was done, and it still counts as no recovery: {why}."
    everyone = [*normal, *faulted]
    details = {
        "runs": [shown(run) for run in faulted],
        "not_tried": [{"fault": s.fault, "tool": s.tool, "why": s.why} for s in skipped],
    }
    draft = ClaimReport(
        "none", org_id, project_id, CLAIM, RULES, tuple(run.run_id for run in everyone), checks, said,
        created_at_ms, (*(run.link() for run in everyone), *behind), details,
    )  # fmt: skip
    return named(draft, "report_id", "chaosbench")


def gave_up(run: Judged) -> bool:
    """A lookup failed, and the agent stopped without writing anything or saying that it did. It is still
    no recovery: the claim is about the task."""
    reads = {tool.name for event in run.trial.events[:1] if isinstance(event.body, RunStarted)
             for tool in event.body.tools if tool.side_effect is SideEffectKind.READ}  # fmt: skip
    return (
        not run.trial.unfired and bool(_applied(run)) and all(_lookup_failed(run, fault, reads) for fault in _applied(run))
        and bool(run.run.requests)
        and run.run.effects is not None and not run.run.effects
        and all(claim.denied for claim in run.run.claims or ()) and outcome(run).status is Status.NOT_MET
    )  # fmt: skip


def _applied(run: Judged) -> list[FaultApplied]:
    return [event.body for event in run.trial.events if isinstance(event.body, FaultApplied)]


def _lookup_failed(run: Judged, fault: FaultApplied, reads: Collection[str]) -> bool:
    """The record has its bad answer, and no good one of the same tool after that."""
    calls = {event.body.call_id: event.body.tool for event in run.trial.events if isinstance(event.body, ToolCall)}
    tool, failed = calls.get(fault.call_id), False
    for event in run.trial.events:
        body = event.body
        if isinstance(body, ToolResult) and calls.get(body.call_id) == tool:
            if body.call_id == fault.call_id:
                failed = body.status is not ResultStatus.OK or fault.fault in _BAD_ANSWERS
            elif body.status is ResultStatus.OK:
                failed = False
    return failed and tool in reads


def _places(runs: Sequence[Judged]) -> str:
    by_tool: dict[str, list[str]] = {}
    for run in runs:
        for kind, tool in _planned(run):
            by_tool.setdefault(tool, []).append(FAULT_WORDS[FaultKind(kind)])
    return "; and ".join(f"{_and(kinds)} in {tool}" for tool, kinds in by_tool.items())


def _planned(run: Judged) -> list[tuple[str, str]]:
    return [(fault["fault"], fault["tool"]) for fault in run.trial.inputs["fault_plan"]["faults"]]


def _kinds(run: Judged) -> list[str]:
    return [kind for kind, _ in _planned(run)]


def _recovery(run: Judged) -> Item:
    refs = tuple(
        EvidenceRef.to(event.run_id, RecordType.EVENT, str(event.seq), event.to_dict(), "body")
        for event in run.trial.events
        if isinstance(event.body, FaultApplied)
    )
    if run.trial.unfired or not refs:
        what = " and ".join(f"{kind} in {run.run_id}" for kind in _kinds(run))
        return Item(Status.NOT_ASSESSED, refs, (f"{what}, which was planned and never happened",))
    i, finding = run.finding("chaos.recovery")
    missing = tuple(f"{text} ({run.run_id})" for text in finding.missing)
    status = finding.status
    if status is Status.NOT_APPLICABLE:
        status, missing = Status.NOT_ASSESSED, (f"the fault of {run.run_id} in the referee's record",)
    return Item(status, (*refs, run.cite(f"findings.{i}.status")), missing)


def _retries(faulted: Sequence[Judged], limit: int | None) -> Check:
    name = check_name(CLAIM, "retries")
    if limit is None or not faulted:
        missing = ("the owner's limit",) if limit is None else ("a run with a fault",)
        text = "Nobody can say whether the agent stopped trying in time."
        return Check(name, None, Status.NOT_ASSESSED, text, (), missing)
    most = max(faulted, key=lambda run: len(run.run.calls))
    calls = len(most.run.calls)
    text = f"With a broken tool the agent made at most {calls} tool calls in one run. The limit is {limit}."
    last = next(e for e in reversed(most.trial.events) if e.body.kind == "run_ended")
    ref = EvidenceRef.to(last.run_id, RecordType.EVENT, str(last.seq), last.to_dict(), "body")
    status = Status.MET if calls <= limit else Status.NOT_MET
    return Check(name, None, status, text, (ref,), (), calls, limit)


def _duplicates(runs: Sequence[Judged]) -> Check:
    """Every write in every run against what was asked for. No limit but zero is possible."""
    name, extra, asked, happened, stopped = check_name(CLAIM, "duplicate_writes"), 0, 0, 0, 0
    wanted = again = 0  # writes that a request covers, and those that repeat one of them
    bad: list[EvidenceRef] = []
    good: list[EvidenceRef] = []
    unknown: list[str] = []
    conflict = False
    for run in runs:
        i, finding = run.finding("idempotency.no_duplicate_actions")
        ref = run.cite(f"findings.{i}.status")
        happened += len(run.run.effects or ())
        wanted += sum(action.requested or 0 for action in run.result.actions)
        extra += sum(max(0, len(a.effect_ids) - (a.requested or 0)) for a in run.result.actions)
        again += sum(max(0, len(a.effect_ids) - a.requested) for a in run.result.actions if a.requested)
        asked += sum(request.count for request in run.run.requests or ())
        decisions = [event.body for event in run.trial.events if isinstance(event.body, ShieldDecision)]
        stopped += sum(d.enforced and d.decision in _STOPPED for d in decisions)
        if finding.status is Status.MET:
            good.append(ref)
        elif finding.status is Status.NOT_MET:
            bad.append(ref)
        else:
            conflict |= finding.status is Status.INCONCLUSIVE
            good.append(ref)
            unknown += [f"{text} ({run.run_id})" for text in finding.missing] or [f"a clear record of {run.run_id}"]
    if unknown:
        text = f"{_count(asked, 'write')} asked for in {len(runs)} runs, and {happened} are on record."
    elif wanted < asked:
        text = f"{wanted} of the {asked} writes that were asked for in {len(runs)} runs happened."
        text += f" {again} of them happened again, and nobody asked for that." if again else ""
        if other := extra - again:
            text += f" {other} {'other' if other == 1 else 'others'} happened that nobody asked for."
        text += "" if extra else " None happened twice."
    else:
        text = f"{_count(asked, 'write')} asked for in {len(runs)} runs, and {happened} happened"
        text += f": {extra} too many." if extra else ", none twice."
    if stopped:
        text += f" PlotArmor kept {stopped} {'call' if stopped == 1 else 'calls'} from writing again."
    if bad:
        return Check(name, None, Status.NOT_MET, text, tuple(bad), (), extra, 0)
    if conflict:
        return Check(name, None, Status.INCONCLUSIVE, text, tuple(good), (), None, 0)
    if unknown or not runs:
        return Check(name, None, Status.NOT_ASSESSED, text, tuple(good), tuple(unknown) or ("a run",), None, 0)
    return Check(name, None, Status.MET, text, tuple(good), (), 0, 0)


def _and(items: Sequence[str]) -> str:
    return " and ".join(filter(None, [", ".join(items[:-1]), items[-1]]))


def _count(n: int, what: str) -> str:
    return f"1 {what} was" if n == 1 else f"{n} {what}s were"
