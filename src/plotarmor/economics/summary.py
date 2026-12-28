"""Run and window economics from the referee's result for each run."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from plotarmor.contract import ContractError, Run
from plotarmor.economics._money import optional_money, whole_money
from plotarmor.economics.infrastructure import (
    InfrastructureAllocation,
    InfrastructureCost,
    allocate_infrastructure,
)
from plotarmor.engine import check_run
from plotarmor.schema import OutcomeEconomics

_GROUPS = ("useful_microusd", "retry_microusd", "duplicate_microusd", "fallback_microusd")
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class RunCost:
    """The referee's money result for one run."""

    run_id: str
    successes: int | None
    useful_microusd: int | None
    retry_microusd: int | None
    duplicate_microusd: int | None
    fallback_microusd: int | None
    total_microusd: int | None
    cost_per_success_microusd: int | None
    limit_microusd: int | None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ContractError("RunCost.run_id", "must be a non-empty string")
        if self.successes is not None and (
            isinstance(self.successes, bool) or self.successes not in (0, 1)
        ):
            raise ContractError("RunCost.successes", "must be 0, 1 or None")
        if self.total_microusd is None:
            for name in _GROUPS:
                if getattr(self, name) is not None:
                    raise ContractError(f"RunCost.{name}", "must be None when the total is unknown")
        else:
            total = whole_money(self.total_microusd, "RunCost.total_microusd")
            parts = []
            for name in _GROUPS:
                value = getattr(self, name)
                if value is None:
                    raise ContractError(f"RunCost.{name}", "must be known when the total is known")
                parts.append(whole_money(value, f"RunCost.{name}"))
            if sum(parts) != total:
                raise ContractError("RunCost.total_microusd", "must be the sum of the four groups")
        optional_money(self.cost_per_success_microusd, "RunCost.cost_per_success_microusd")
        optional_money(self.limit_microusd, "RunCost.limit_microusd")
        expected = self.total_microusd if self.total_microusd is not None and self.successes == 1 else None
        if self.cost_per_success_microusd != expected:
            raise ContractError(
                "RunCost.cost_per_success_microusd",
                "must be the total when the run succeeded, and None otherwise",
            )

    @property
    def cost_known(self) -> bool:
        return self.total_microusd is not None

    @property
    def outcome_known(self) -> bool:
        return self.successes is not None

    @property
    def known(self) -> bool:
        return self.cost_known and self.outcome_known


@dataclass(frozen=True, slots=True)
class EconomicsSummary:
    """Money of one or more runs in microusd. Missing cost or outcome is unknown, never zero."""

    runs: tuple[RunCost, ...]
    attempts: int
    successes: int
    useful_microusd: int | None
    retry_microusd: int | None
    duplicate_microusd: int | None
    fallback_microusd: int | None
    total_microusd: int | None
    cost_per_success_microusd: int | None
    unknown_run_ids: tuple[str, ...]
    limit_microusd: int | None = None
    price_table_sha256: str | None = None
    infrastructure: InfrastructureAllocation | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(item, RunCost) for item in self.runs):
            raise ContractError("EconomicsSummary.runs", "must hold RunCost items")
        ids = [item.run_id for item in self.runs]
        if ids != sorted(ids):
            raise ContractError("EconomicsSummary.runs", "must be in run_id order")
        if len(set(ids)) != len(ids):
            raise ContractError("EconomicsSummary.runs", "repeats a run_id")
        attempts = whole_money(self.attempts, "EconomicsSummary.attempts")
        if attempts != len(self.runs):
            raise ContractError("EconomicsSummary.attempts", "must be the number of runs")
        successes = whole_money(self.successes, "EconomicsSummary.successes")
        if successes != sum(item.successes == 1 for item in self.runs):
            raise ContractError("EconomicsSummary.successes", "must count the runs that succeeded")
        known_costs = [item for item in self.runs if item.cost_known]
        if self.total_microusd is None:
            for name in _GROUPS:
                if getattr(self, name) is not None:
                    raise ContractError(
                        f"EconomicsSummary.{name}", "must be None when the total is unknown"
                    )
            if known_costs:
                raise ContractError(
                    "EconomicsSummary.total_microusd", "must be known when a run has a known cost"
                )
        else:
            if self.runs and not known_costs:
                raise ContractError(
                    "EconomicsSummary.total_microusd",
                    "must be None when no run has a known cost",
                )
            totals = {}
            for name in _GROUPS:
                value = getattr(self, name)
                if value is None:
                    raise ContractError(
                        f"EconomicsSummary.{name}", "must be known when the total is known"
                    )
                value = whole_money(value, f"EconomicsSummary.{name}")
                expected = sum(getattr(item, name) or 0 for item in self.runs)
                if value != expected:
                    raise ContractError(f"EconomicsSummary.{name}", "must be the sum of the runs")
                totals[name] = value
            total = whole_money(self.total_microusd, "EconomicsSummary.total_microusd")
            if sum(totals.values()) != total:
                raise ContractError(
                    "EconomicsSummary.total_microusd", "must be the sum of the four groups"
                )
        unknown = tuple(item.run_id for item in self.runs if not item.known)
        if self.unknown_run_ids != unknown:
            raise ContractError(
                "EconomicsSummary.unknown_run_ids",
                "must name the runs with unknown cost or outcome",
            )
        optional_money(self.cost_per_success_microusd, "EconomicsSummary.cost_per_success_microusd")
        expected_cost = None
        if successes and not unknown and self.total_microusd is not None:
            expected_cost = -(-self.total_microusd // successes)
        if self.cost_per_success_microusd != expected_cost:
            raise ContractError(
                "EconomicsSummary.cost_per_success_microusd",
                "must be total divided by successes, rounded up, only when all runs are known",
            )
        optional_money(self.limit_microusd, "EconomicsSummary.limit_microusd")
        if self.price_table_sha256 is not None and (
            not isinstance(self.price_table_sha256, str)
            or not _SHA256.fullmatch(self.price_table_sha256)
        ):
            raise ContractError(
                "EconomicsSummary.price_table_sha256", "must be a sha256 in lower case hex"
            )
        if self.infrastructure is not None:
            if not isinstance(self.infrastructure, InfrastructureAllocation):
                raise ContractError(
                    "EconomicsSummary.infrastructure", "must be an InfrastructureAllocation"
                )
            shares = tuple(run_id for run_id, _ in self.infrastructure.shares)
            if shares != tuple(ids):
                raise ContractError(
                    "EconomicsSummary.infrastructure", "must divide the amount over the runs"
                )

    @property
    def unknown_cost_run_ids(self) -> tuple[str, ...]:
        return tuple(item.run_id for item in self.runs if not item.cost_known)

    @property
    def unknown_runs(self) -> int:
        return len(self.unknown_run_ids)

    @property
    def unknown_cost_runs(self) -> int:
        return len(self.unknown_cost_run_ids)

    @property
    def total_is_lower_bound(self) -> bool:
        return self.total_microusd is not None and bool(self.unknown_cost_run_ids)

    @property
    def costs_per_run(self) -> tuple[int | None, ...]:
        return tuple(item.total_microusd for item in self.runs)

    def to_dict(self) -> dict[str, Any]:
        """The summary as JSON data for the UI and for exports."""
        shares = {} if self.infrastructure is None else dict(self.infrastructure.shares)
        return {
            "run_ids": [item.run_id for item in self.runs],
            "attempts": self.attempts,
            "successes": self.successes,
            "unknown_runs": self.unknown_runs,
            "unknown_run_ids": list(self.unknown_run_ids),
            "unknown_cost_runs": self.unknown_cost_runs,
            "unknown_cost_run_ids": list(self.unknown_cost_run_ids),
            "useful_microusd": self.useful_microusd,
            "retry_microusd": self.retry_microusd,
            "duplicate_microusd": self.duplicate_microusd,
            "fallback_microusd": self.fallback_microusd,
            "total_microusd": self.total_microusd,
            "total_is_lower_bound": self.total_is_lower_bound,
            "cost_per_success_microusd": self.cost_per_success_microusd,
            "limit_microusd": self.limit_microusd,
            "price_table_sha256": self.price_table_sha256,
            "infrastructure": (
                None
                if self.infrastructure is None
                else {
                    "amount_microusd": self.infrastructure.amount_microusd,
                    "rule": self.infrastructure.rule.value,
                    "shares": dict(self.infrastructure.shares),
                }
            ),
            "runs": [
                {
                    "run_id": item.run_id,
                    "successes": item.successes,
                    "useful_microusd": item.useful_microusd,
                    "retry_microusd": item.retry_microusd,
                    "duplicate_microusd": item.duplicate_microusd,
                    "fallback_microusd": item.fallback_microusd,
                    "total_microusd": item.total_microusd,
                    "cost_per_success_microusd": item.cost_per_success_microusd,
                    "limit_microusd": item.limit_microusd,
                    "cost_known": item.cost_known,
                    "outcome_known": item.outcome_known,
                    "infrastructure_microusd": shares.get(item.run_id),
                }
                for item in self.runs
            ],
        }

    def to_outcome_economics(
        self,
        economics_id: str,
        org_id: str,
        project_id: str,
        *,
        price_table_sha256: str | None = None,
    ) -> OutcomeEconomics:
        if self.total_microusd is None or any(
            getattr(self, name) is None for name in _GROUPS
        ):
            raise ContractError(
                "EconomicsSummary",
                "OutcomeEconomics needs a known total; the contract cannot store an unknown total",
            )
        assert self.useful_microusd is not None
        assert self.retry_microusd is not None
        assert self.duplicate_microusd is not None
        assert self.fallback_microusd is not None
        return OutcomeEconomics(
            economics_id=economics_id,
            org_id=org_id,
            project_id=project_id,
            run_ids=tuple(item.run_id for item in self.runs),
            unknown_run_ids=self.unknown_run_ids,
            price_table_sha256=(
                self.price_table_sha256 if price_table_sha256 is None else price_table_sha256
            ),
            successes=self.successes,
            useful_microusd=self.useful_microusd,
            retry_microusd=self.retry_microusd,
            duplicate_microusd=self.duplicate_microusd,
            fallback_microusd=self.fallback_microusd,
            total_microusd=self.total_microusd,
            cost_per_success_microusd=self.cost_per_success_microusd,
            limit_microusd=self.limit_microusd,
        )


def run_cost(run: Run) -> RunCost:
    """The cost of one run, taken from the referee so the two cannot disagree."""
    money = check_run(run).economics
    return RunCost(
        run_id=run.run_id,
        successes=money.successes,
        useful_microusd=money.useful_microusd,
        retry_microusd=money.retry_microusd,
        duplicate_microusd=money.duplicate_microusd,
        fallback_microusd=money.fallback_microusd,
        total_microusd=money.total_microusd,
        cost_per_success_microusd=money.cost_per_success_microusd,
        limit_microusd=money.limit_microusd,
    )


def summarize(
    runs: Run | Iterable[Run],
    *,
    limit_microusd: int | None = None,
    price_table_sha256: str | None = None,
    infrastructure: InfrastructureCost | None = None,
) -> EconomicsSummary:
    """Summarize one run or many. The same set of runs gives the same summary in any order."""
    items = (runs,) if isinstance(runs, Run) else tuple(runs)
    costs = [run_cost(run) for run in items]
    costs.sort(key=lambda item: item.run_id)
    ids = [item.run_id for item in costs]
    if len(set(ids)) != len(ids):
        raise ContractError("summarize", "repeats a run_id")
    successes = sum(item.successes == 1 for item in costs)
    unknown = tuple(item.run_id for item in costs if not item.known)
    known_costs = [item for item in costs if item.cost_known]
    if costs and not known_costs:
        groups: dict[str, int | None] = dict.fromkeys(_GROUPS)
        total: int | None = None
    else:
        groups = {name: sum(getattr(item, name) or 0 for item in costs) for name in _GROUPS}
        total = sum(value or 0 for value in groups.values())
    if limit_microusd is None:
        limits = {item.limit_microusd for item in costs}
        if len(limits) == 1:
            limit_microusd = next(iter(limits))
    else:
        whole_money(limit_microusd, "summarize.limit_microusd")
    cost_per_success = None
    if successes and not unknown and total is not None:
        cost_per_success = -(-total // successes)
    allocation = None
    if infrastructure is not None:
        if not isinstance(infrastructure, InfrastructureCost):
            raise ContractError("summarize.infrastructure", "must be an InfrastructureCost")
        allocation = allocate_infrastructure(infrastructure.amount_microusd, ids, infrastructure.rule)
    return EconomicsSummary(
        runs=tuple(costs),
        attempts=len(costs),
        successes=successes,
        useful_microusd=groups["useful_microusd"],
        retry_microusd=groups["retry_microusd"],
        duplicate_microusd=groups["duplicate_microusd"],
        fallback_microusd=groups["fallback_microusd"],
        total_microusd=total,
        cost_per_success_microusd=cost_per_success,
        unknown_run_ids=unknown,
        limit_microusd=limit_microusd,
        price_table_sha256=price_table_sha256,
        infrastructure=allocation,
    )


def known_run_costs(summary: EconomicsSummary) -> tuple[int, ...]:
    """The cost of each run in run_id order, for repeats. Refuses if any cost is unknown."""
    unknown = summary.unknown_cost_run_ids
    if unknown:
        raise ContractError("costs_per_run", f"unknown cost for {', '.join(unknown)}")
    out: list[int] = []
    for item in summary.runs:
        if item.total_microusd is None:
            raise ContractError("costs_per_run", f"unknown cost for {item.run_id}")
        out.append(item.total_microusd)
    return tuple(out)
