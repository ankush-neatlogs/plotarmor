"""Repeats of one task, compared: did the agent do the same thing each time?

A repeat is a trial without faults, with the referee's result. Everything here counts recorded runs.
It says nothing about runs that nobody made.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.agents import Trial
from plotarmor.contract import Finding, Run, RunResult, Status
from plotarmor.schema import (
    Check,
    ClaimName,
    ClaimReport,
    ContractError,
    EvidenceRef,
    RecordRef,
    RecordType,
    ToolCall,
    sha256_of,
)
from plotarmor.schema.results import check_name, named

RULES = "stability/1"
CLAIM = ClaimName.STABILITY


@dataclass(frozen=True, slots=True)
class Judged:
    """One trial with what the referee made of its events."""

    trial: Trial
    run: Run
    result: RunResult

    @property
    def run_id(self) -> str:
        return self.result.run_id

    def finding(self, check: str) -> tuple[int, Finding]:
        return next((i, f) for i, f in enumerate(self.result.findings) if f.check == check)

    def cite(self, path: str) -> EvidenceRef:
        kind = RecordType.RUN_RESULT
        return EvidenceRef.to(self.run_id, kind, self.run_id, self.result.to_dict(), path)

    def link(self) -> RecordRef:
        return RecordRef(RecordType.RUN_RESULT, self.run_id, sha256_of(self.result.to_dict()))


@dataclass(frozen=True, slots=True)
class Item:
    """What one run adds to a share. `status` is met, not_met or what is wrong with the evidence."""

    status: Status
    evidence: tuple[EvidenceRef, ...]
    missing: tuple[str, ...] = ()


def share(claim: ClaimName, name: str, items: Sequence[Item], lowest: float | None, what: str) -> Check:
    """Hold the share of runs that are met against `lowest`. `what` completes "4 of 5 runs ...".

    A run that nobody can judge counts neither way: the check is decided only if it would come out the
    same whether that run was good or bad.
    """
    full, total = check_name(claim, name), len(items)
    good = sum(item.status is Status.MET for item in items)
    bad = sum(item.status is Status.NOT_MET for item in items)
    text = f"{good} of {total} runs {what}."
    if total and good + bad < total:
        text += f" {total - good - bad} could not be judged."
    missing = [] if lowest is not None else ["the owner's limit"]
    missing += [] if total else ["a run"]
    if lowest is None or not total:
        return Check(full, None, Status.NOT_ASSESSED, text, (), tuple(missing), None, lowest)
    if good / total >= lowest:
        status = Status.MET
    elif (total - bad) / total < lowest:
        status = Status.NOT_MET
    else:
        unclear = any(item.status is Status.INCONCLUSIVE for item in items)
        status = Status.INCONCLUSIVE if unclear else Status.NOT_ASSESSED
    decided = status in (Status.MET, Status.NOT_MET)
    shown = [item for item in items if item.status is status] if decided else items
    refs = tuple(dict.fromkeys(ref for item in shown for ref in item.evidence))
    if status is Status.NOT_ASSESSED:
        gaps = dict.fromkeys(text for item in items if item.status is status for text in item.missing)
        return Check(full, None, status, text, refs, tuple(gaps) or ("a clear result",), good / total, lowest)
    return Check(full, None, status, text, refs, (), good / total, lowest)


def outcome(run: Judged) -> Item:
    """Whether exactly what was asked for happened."""
    i, finding = run.finding("outcome.requested_effects")
    missing = tuple(f"{text} ({run.run_id})" for text in finding.missing)
    return Item(finding.status, (run.cite(f"findings.{i}.status"),), missing)


def report(
    org_id: str, project_id: str, runs: Sequence[Judged], limits: Mapping[str, Any], created_at_ms: int,
    behind: Sequence[RecordRef] = (), gaps: Sequence[Check] = (),
) -> ClaimReport:  # fmt: skip
    """The claim Stability for repeats of one scenario without a fault. `limits` has a lowest share for
    each kind of sameness, and the largest spread of the cost. A limit that is not set leaves its check
    open. `behind` links more records that this rests on, such as the scenario and the passports. `gaps` are
    reasons, found elsewhere, why the runs cannot be compared."""
    if len({sha256_of(run.trial.inputs) for run in runs}) > 1:
        raise ContractError("runs", "are not repeats: the agent, the tools, the task or the start differ")
    if any(run.trial.inputs["fault_plan"]["faults"] for run in runs):
        raise ContractError("runs", "have faults. A repeat with another fault is not the same task")
    done = share(CLAIM, "completion", [outcome(run) for run in runs], limits.get("min_completion_rate"),
                 "did exactly what was asked")  # fmt: skip
    checks = [
        _same("tools", runs, limits, "used the same tools in the same order", _tools),
        _same("outputs", runs, limits, "told the customer the same facts", _claims),
        _same("side_effects", runs, limits, "changed the same things", _effects),
        done,
    ]
    costs = [run.result.economics.total_microusd for run in runs]
    if None not in costs:
        checks.append(_cost(runs, limits.get("max_cost_spread")))
    checks += gaps
    good = sum(outcome(run).status is Status.MET for run in runs)
    differ = [_WORDS[c.check.split(".")[1]] for c in checks if c is not done and c.measured not in (None, 1.0, 0.0)]
    rest = f"The runs differ in {' and '.join(differ)}." if differ else "All runs were alike."
    if None in costs:
        rest += " Their cost is not known, so it was not compared."
    said = f"The same task was run {len(runs)} times without a fault: {good} times it did exactly what was asked. {rest}"
    details = {"runs": [shown(run) for run in runs]}
    draft = ClaimReport(
        "none", org_id, project_id, CLAIM, RULES, tuple(run.run_id for run in runs), tuple(checks), said,
        created_at_ms, (*(run.link() for run in runs), *behind), details,
    )  # fmt: skip
    return named(draft, "report_id", "stability")


_WORDS = {"tools": "the tools", "outputs": "the answer", "side_effects": "what they changed", "cost": "the cost"}

_Value = tuple[Any, tuple[EvidenceRef, ...]] | str  # what is compared and where it is, or what is missing


def _same(name: str, runs: Sequence[Judged], limits: Mapping[str, Any], what: str, value: Any) -> Check:
    """How many runs did what most runs did."""
    found: list[_Value] = [value(run) for run in runs]
    known = Counter(sha256_of(item[0]) for item in found if not isinstance(item, str))
    most = known.most_common(1)[0][0] if known else ""
    items = [
        Item(Status.NOT_ASSESSED, (), (item,)) if isinstance(item, str)
        else Item(Status.MET if sha256_of(item[0]) == most else Status.NOT_MET, item[1])
        for item in found
    ]  # fmt: skip
    return share(CLAIM, name, items, limits.get(f"min_same_{name}_rate"), what)


def _tools(run: Judged) -> _Value:
    calls = [event for event in run.trial.events if isinstance(event.body, ToolCall)]
    refs = tuple(
        EvidenceRef.to(e.run_id, RecordType.EVENT, str(e.seq), e.to_dict(), "body.tool") for e in calls
    )
    return [event.body.tool for event in calls if isinstance(event.body, ToolCall)], refs or (run.cite("run_id"),)


def _claims(run: Judged) -> _Value:
    """The facts and not the words: no two answers of a model are worded alike."""
    if run.run.claims is None:
        return f"the final message of {run.run_id}"
    if run.run.unclassified_text:
        return f"a reading of the whole final message of {run.run_id}"
    labels = {receipt.claim_id: receipt.label.value for receipt in run.result.receipts}
    facts = [[c.type, c.tool, c.subject, c.asserts, labels.get(c.id)] for c in run.run.claims]
    return sorted(facts, key=sha256_of), (run.cite("receipts"),)


def _effects(run: Judged) -> _Value:
    if run.run.effects is None:
        return f"the effects of {run.run_id}, read back from the target system"
    changed = [[effect.tool, effect.fields] for effect in run.run.effects]
    return sorted(changed, key=sha256_of), (run.cite("actions"),)


def _cost(runs: Sequence[Judged], limit: float | None) -> Check:
    """The largest cost of a run over the smallest, less one: 0.2 means up to 20% more."""
    costs = [run.result.economics.total_microusd for run in runs]
    missing = [f"the cost of {run.run_id}" for run, cost in zip(runs, costs, strict=True) if cost is None]
    missing += [] if limit is not None else ["the owner's limit"]
    known = [cost for cost in costs if cost is not None]
    name = check_name(CLAIM, "cost")
    if missing or limit is None or not known or min(known) == 0:
        text = "How much the cost of a run varies is not known."
        return Check(name, None, Status.NOT_ASSESSED, text, (), tuple(missing) or ("a run that cost something",))
    spread = max(known) / min(known) - 1
    text = f"A run cost from ${min(known) / 1e6:.4f} to ${max(known) / 1e6:.4f}."
    refs = tuple(run.cite("economics.total_microusd") for run in runs)
    status = Status.MET if spread <= limit else Status.NOT_MET
    return Check(name, None, status, text, refs, (), round(spread, 4), limit)


def shown(run: Judged) -> dict[str, Any]:
    """One run in one line of a table."""
    return {
        "run_id": run.run_id,
        "outcome": outcome(run).status.value,
        "calls": len(run.run.calls),
        "effects": None if run.run.effects is None else len(run.run.effects),
        "cost_microusd": run.result.economics.total_microusd,
        "faults": [f"{fault['tool']}: {fault['fault']}" for fault in run.trial.inputs["fault_plan"]["faults"]],
    }
