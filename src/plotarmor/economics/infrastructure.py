"""Owner-stated infrastructure cost divided over the runs of a window."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from plotarmor.contract import ContractError
from plotarmor.economics._money import whole_money


class InfrastructureRule(StrEnum):
    EQUAL_PER_RUN = "equal_per_run"


@dataclass(frozen=True, slots=True)
class InfrastructureCost:
    """An amount that the owner states for one window, and the rule that divides it over its runs."""

    amount_microusd: int
    rule: InfrastructureRule = InfrastructureRule.EQUAL_PER_RUN

    def __post_init__(self) -> None:
        whole_money(self.amount_microusd, "InfrastructureCost.amount_microusd")
        if not isinstance(self.rule, InfrastructureRule):
            raise ContractError(
                "InfrastructureCost.rule", f"must be {InfrastructureRule.EQUAL_PER_RUN.value!r}"
            )


@dataclass(frozen=True, slots=True)
class InfrastructureAllocation:
    """The amount shown apart from model and tool cost, with one share for each run."""

    amount_microusd: int
    rule: InfrastructureRule
    shares: tuple[tuple[str, int], ...]

    def __post_init__(self) -> None:
        whole_money(self.amount_microusd, "InfrastructureAllocation.amount_microusd")
        if not isinstance(self.rule, InfrastructureRule):
            raise ContractError(
                "InfrastructureAllocation.rule",
                f"must be {InfrastructureRule.EQUAL_PER_RUN.value!r}",
            )
        if not self.shares:
            raise ContractError("InfrastructureAllocation.shares", "must have at least one run")
        ids = []
        total = 0
        for index, pair in enumerate(self.shares):
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ContractError(
                    f"InfrastructureAllocation.shares[{index}]", "must be a (run_id, microusd) pair"
                )
            run_id, share = pair
            if not isinstance(run_id, str) or not run_id.strip():
                raise ContractError(
                    f"InfrastructureAllocation.shares[{index}].run_id", "must be a non-empty string"
                )
            ids.append(run_id)
            total += whole_money(share, f"InfrastructureAllocation.shares[{index}].microusd")
        if ids != sorted(ids):
            raise ContractError("InfrastructureAllocation.shares", "must be in run_id order")
        if len(set(ids)) != len(ids):
            raise ContractError("InfrastructureAllocation.shares", "repeats a run_id")
        if total != self.amount_microusd:
            raise ContractError(
                "InfrastructureAllocation.amount_microusd", "must be the sum of the shares"
            )

    @property
    def shares_by_run(self) -> dict[str, int]:
        return dict(self.shares)


def allocate_infrastructure(
    amount_microusd: int,
    run_ids: Iterable[str],
    rule: InfrastructureRule = InfrastructureRule.EQUAL_PER_RUN,
) -> InfrastructureAllocation:
    """Divide the amount over the runs. The remainder goes to the first run ids in sorted order."""
    amount = whole_money(amount_microusd, "allocate_infrastructure.amount_microusd")
    if not isinstance(rule, InfrastructureRule):
        raise ContractError(
            "allocate_infrastructure.rule", f"must be {InfrastructureRule.EQUAL_PER_RUN.value!r}"
        )
    ids = list(run_ids)
    if not ids:
        raise ContractError("allocate_infrastructure.run_ids", "must name at least one run")
    during = set()
    for run_id in ids:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ContractError("allocate_infrastructure.run_ids", "must hold non-empty strings")
        if run_id in during:
            raise ContractError("allocate_infrastructure.run_ids", f"repeats run_id {run_id!r}")
        during.add(run_id)
    ordered = sorted(ids)
    base, extra = divmod(amount, len(ordered))
    shares = tuple(
        (run_id, base + (1 if index < extra else 0))
        for index, run_id in enumerate(ordered)
    )
    return InfrastructureAllocation(amount, rule, shares)
