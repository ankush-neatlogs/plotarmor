"""The checks of the claim `economics`. They need no other lane: the stored cost record decides."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from plotarmor.certificate.policy import Policy
from plotarmor.contract import Status
from plotarmor.schema import Certificate, Check, ClaimName, EvidenceRef, OutcomeEconomics, RecordType
from plotarmor.schema.results import check_name

COST_LIMIT = "max_cost_per_success_microusd"  # its name in `Policy.limits`
COST = "cost_per_success_microusd"  # the behavior that this claim compares in production, not `drift`


def cost_checks(
    result: OutcomeEconomics, policy: Policy, baseline: Certificate | None = None
) -> tuple[Check, ...]:
    """The cost for each success against the owner's limit, and against the limit for production."""
    limit = policy.limits.get(COST_LIMIT)
    if isinstance(limit, bool) or not isinstance(limit, (int, float)):
        limit = None
    out = [_cost("cost_per_success", None, result, limit, lambda cost: limit is not None and cost <= limit)]
    for item in baseline.behaviors if baseline else ():
        if item.name == COST:
            low, high = item.lowest or 0, float("inf") if item.highest is None else item.highest
            shown = {"lowest": item.lowest, "highest": item.highest, "baseline": item.measured}
            out.append(_cost("cost_drift", COST, result, shown, _between(low, high)))
    return tuple(out)


def _between(low: float, high: float) -> Callable[[int], bool]:
    return lambda cost: low <= cost <= high


def _cost(
    name: str, subject: str | None, result: OutcomeEconomics, limit: Any, holds: Callable[[int], bool]
) -> Check:
    check, cost = check_name(ClaimName.ECONOMICS, name), result.cost_per_success_microusd

    def cite(path: str) -> tuple[EvidenceRef, ...]:
        kind = RecordType.ECONOMICS
        return (EvidenceRef.to(None, kind, result.economics_id, result.to_dict(), path),)

    if limit is None or result.unknown_run_ids or not result.run_ids:
        missing = [] if limit is not None else [f"the owner's limit {COST_LIMIT}"]
        missing += [f"the cost or outcome of {run_id}" for run_id in result.unknown_run_ids[:10]]
        missing += [] if result.run_ids else ["a run"]
        text = "The cost for each success cannot be judged."
        return Check(check, subject, Status.NOT_ASSESSED, text, (), tuple(missing), cost, limit)
    if cost is None:
        text = f"{len(result.run_ids)} runs cost money, and none did what was asked."
        return Check(check, subject, Status.NOT_MET, text, cite("successes"), (), None, limit)
    text = f"${cost / 1e6:.4f} for each of {result.successes} successes in {len(result.run_ids)} runs."
    if isinstance(limit, (int, float)):
        text += f" The limit is ${limit / 1e6:.4f}."
    status = Status.MET if holds(cost) else Status.NOT_MET
    return Check(check, subject, status, text, cite("cost_per_success_microusd"), (), cost, limit)
