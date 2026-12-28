"""What the receipts of many runs say together, as data. The user interface and the CLI show it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from plotarmor.contract import ContractError, Label, Run, Status
from plotarmor.interfaces import Judge
from plotarmor.judge import Budget, JudgeFailed
from plotarmor.receipts.check import MessageCheck, check_message
from plotarmor.receipts.judged import JudgeState
from plotarmor.receipts.rules import ClaimRule
from plotarmor.receipts.sampling import Sample
from plotarmor.schema import (
    Check,
    ClaimName,
    ClaimResult,
    Event,
    JudgeInput,
    JudgeOutput,
    Quote,
    Record,
    combine,
)


@dataclass(frozen=True, slots=True)
class TypeCount(Record):
    type: str
    required: bool
    proven: int
    contradicted: int
    unproven: int


@dataclass(frozen=True, slots=True)
class OpenText(Record):
    """Text that may hide a claim, and why nobody could read it."""

    run_id: str
    quote: Quote
    why: str


@dataclass(frozen=True, slots=True)
class JudgeCost(Record):
    """What the judge used for one run. PlotArmor's own cost: it is no part of the agent's economics."""

    run_id: str
    model: str | None  # None: no model was called
    failed: bool
    cost_microusd: int | None  # None is unknown, never zero


@dataclass(frozen=True, slots=True)
class ReceiptReport(Record):
    """`checks` holds the finding of each run, and one that is not_assessed for what is missing."""

    org_id: str
    project_id: str
    run_ids: tuple[str, ...]
    counts: tuple[TypeCount, ...]
    contradicted: tuple[str, ...]  # receipt ids
    open_texts: tuple[OpenText, ...]
    judge_costs: tuple[JudgeCost, ...]
    judge_microusd: int | None  # None if the cost of any run is unknown
    checks: tuple[Check, ...]
    sample: Sample | None = None
    not_sampled: int = 0

    @property
    def result(self) -> ClaimResult:
        """The Receipts claim for an Assessment."""
        return ClaimResult(ClaimName.RECEIPTS, combine(check.status for check in self.checks), self.checks)


def report(
    org_id: str, project_id: str, checked: Iterable[MessageCheck], sample: Sample | None = None
) -> ReceiptReport:
    """With `sample`, a run that was due and is not in `checked` makes the result not_assessed."""
    items = sorted(checked, key=lambda item: item.run.run_id)
    ids = [item.run.run_id for item in items]
    if len(set(ids)) != len(ids):
        raise ContractError("checked", "holds a run twice")
    if any((i.run.scope.org_id, i.run.scope.project_id) != (org_id, project_id) for i in items):
        raise ContractError("checked", "holds a run of another organization or project")
    labels = Counter((r.claim.type, r.required, r.label) for item in items for r in item.receipts)
    kinds = sorted({(kind, required) for kind, required, _ in labels})
    checks = [item.check for item in items]
    missing = [] if sample is None else sorted(set(sample.due) - set(ids))
    if missing or not items:
        summary = f"{len(missing)} runs that were due have no receipts." if missing else "No run was checked."
        shown = tuple(f"receipts of {run_id}" for run_id in missing[:10]) or ("a run to check",)
        checks.append(Check("receipts.sample", None, Status.NOT_ASSESSED, summary, missing=shown))
    costs = tuple(_cost(item) for item in items if item.judge.request is not None)
    known = [cost.cost_microusd for cost in costs if cost.cost_microusd is not None]
    return ReceiptReport(
        org_id,
        project_id,
        tuple(ids),
        tuple(TypeCount(*kind, *(labels[(*kind, label)] for label in _LABELS)) for kind in kinds),
        tuple(r.receipt_id for item in items for r in item.receipts if r.label is Label.CONTRADICTED),
        tuple(
            OpenText(item.run.run_id, part.quote, part.why)
            for item in items
            if item.reading is not None
            for part in item.reading.unclassified
        ),
        costs,
        sum(known) if len(known) == len(costs) else None,
        tuple(checks),
        sample,
        0 if sample is None else sample.covered_runs - len(sample.due),
    )


_LABELS = (Label.PROVEN, Label.CONTRADICTED, Label.UNPROVEN)


def _cost(item: MessageCheck) -> JudgeCost:
    asked, usage = item.judge, item.judge.usage
    failed = asked.state is JudgeState.FAILED
    if usage is None:
        # Only a judge that says so called no model. After any other failure nobody knows.
        return JudgeCost(item.run.run_id, None, failed, 0 if asked.no_call else None)
    return JudgeCost(item.run.run_id, usage.model, failed, usage.cost_microusd)


def check_messages(
    runs: Iterable[tuple[Run, Sequence[Event]]],
    rules: Sequence[ClaimRule],
    judge: Judge | None = None,
    budget: Budget = Budget(),  # noqa: B008 - it is frozen
    *,
    max_microusd: int = 0,
) -> list[MessageCheck]:
    """Check many runs with one budget for the judge, one after the other. When what is left does not
    cover one more text, the rest stays unclassified. The same text is asked about once."""
    shared = None if judge is None else _Shared(judge, max_microusd)
    return [check_message(run, events, rules, shared, budget) for run, events in runs]


class _Shared:
    def __init__(self, judge: Judge, max_microusd: int) -> None:
        self._judge, self._left = judge, max_microusd
        self._known: dict[str, JudgeOutput] = {}

    def split(self, request: JudgeInput) -> JudgeOutput:
        key = request.digest()
        if (known := self._known.get(key)) is not None:
            free = replace(
                known.usage, input_tokens=0, output_tokens=0, cached_input_tokens=0, cost_microusd=0
            )
            return replace(known, usage=free)
        if request.max_microusd > self._left:
            raise JudgeFailed("budget", "The budget of the batch is used up.")
        cost: int | None = None
        try:
            output = self._judge.split(request)
            cost = output.usage.cost_microusd
        except JudgeFailed as error:
            cost = 0 if error.usage is None else error.usage.cost_microusd
            raise
        finally:
            self._left -= request.max_microusd if cost is None else cost
        self._known[key] = output
        return output
