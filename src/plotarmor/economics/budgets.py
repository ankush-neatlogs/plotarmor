"""Budget states for a run limit and a window limit. Calculation only; nothing sends alerts."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from plotarmor.contract import ContractError
from plotarmor.economics._money import optional_money, whole_money
from plotarmor.economics.summary import EconomicsSummary

NEAR_NUMERATOR = 4
NEAR_DENOMINATOR = 5


class BudgetState(StrEnum):
    UNDER = "under"
    NEAR = "near"  # at least 80% of the limit, and not over it
    OVER = "over"
    UNKNOWN = "unknown"


_RANK = {
    BudgetState.UNDER: 0,
    BudgetState.NEAR: 1,
    BudgetState.UNKNOWN: 2,
    BudgetState.OVER: 3,
}


@dataclass(frozen=True, slots=True)
class BudgetReport:
    """The state of each run against the per-run limit, and of the window total against its limit."""

    per_run_limit_microusd: int | None
    window_limit_microusd: int | None
    per_run_states: tuple[tuple[str, BudgetState], ...]
    per_run: BudgetState
    window: BudgetState

    def __post_init__(self) -> None:
        optional_money(self.per_run_limit_microusd, "BudgetReport.per_run_limit_microusd")
        optional_money(self.window_limit_microusd, "BudgetReport.window_limit_microusd")
        ids = []
        for index, pair in enumerate(self.per_run_states):
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ContractError(
                    f"BudgetReport.per_run_states[{index}]", "must be a (run_id, state) pair"
                )
            run_id, state = pair
            if not isinstance(run_id, str) or not run_id.strip():
                raise ContractError(
                    f"BudgetReport.per_run_states[{index}].run_id", "must be a non-empty string"
                )
            if not isinstance(state, BudgetState):
                raise ContractError(
                    f"BudgetReport.per_run_states[{index}].state", "must be a BudgetState"
                )
            ids.append(run_id)
        if ids != sorted(ids):
            raise ContractError("BudgetReport.per_run_states", "must be in run_id order")
        if len(set(ids)) != len(ids):
            raise ContractError("BudgetReport.per_run_states", "repeats a run_id")
        if not isinstance(self.per_run, BudgetState) or not isinstance(self.window, BudgetState):
            raise ContractError("BudgetReport", "states must be BudgetState values")
        expected = _worst(state for _, state in self.per_run_states)
        if self.per_run_states and self.per_run is not expected:
            raise ContractError("BudgetReport.per_run", "must be the worst per-run state")
        if not self.per_run_states:
            empty = (
                BudgetState.UNDER
                if self.per_run_limit_microusd is not None
                else BudgetState.UNKNOWN
            )
            if self.per_run is not empty:
                raise ContractError("BudgetReport.per_run", f"must be {empty} without runs")


def _worst(states: Iterable[BudgetState]) -> BudgetState:
    found = list(states)
    if not found:
        return BudgetState.UNDER
    return max(found, key=_RANK.__getitem__)


def budget_state(
    spend_microusd: int | None,
    limit_microusd: int | None,
    *,
    lower_bound: bool = False,
) -> BudgetState:
    """Classify spend against a limit. A lower bound is only over when it already passes the limit."""
    if not isinstance(lower_bound, bool):
        raise ContractError("budget_state.lower_bound", "must be true or false")
    if spend_microusd is None or limit_microusd is None:
        if spend_microusd is not None:
            whole_money(spend_microusd, "budget_state.spend_microusd")
        if limit_microusd is not None:
            whole_money(limit_microusd, "budget_state.limit_microusd")
        return BudgetState.UNKNOWN
    spend = whole_money(spend_microusd, "budget_state.spend_microusd")
    limit = whole_money(limit_microusd, "budget_state.limit_microusd")
    if lower_bound:
        return BudgetState.OVER if spend > limit else BudgetState.UNKNOWN
    if spend > limit:
        return BudgetState.OVER
    if limit == 0:
        return BudgetState.UNDER
    if spend * NEAR_DENOMINATOR >= limit * NEAR_NUMERATOR:
        return BudgetState.NEAR
    return BudgetState.UNDER


def evaluate_budgets(
    summary: EconomicsSummary,
    *,
    per_run_limit_microusd: int | None = None,
    window_limit_microusd: int | None = None,
) -> BudgetReport:
    """Calculate budget states for one run or a window. It returns data and sends nothing."""
    if not isinstance(summary, EconomicsSummary):
        raise ContractError("evaluate_budgets.summary", "must be an EconomicsSummary")
    optional_money(per_run_limit_microusd, "evaluate_budgets.per_run_limit_microusd")
    optional_money(window_limit_microusd, "evaluate_budgets.window_limit_microusd")
    states = tuple(
        (run.run_id, budget_state(run.total_microusd, per_run_limit_microusd))
        for run in summary.runs
    )
    if states:
        per_run = _worst(state for _, state in states)
    else:
        per_run = (
            BudgetState.UNDER if per_run_limit_microusd is not None else BudgetState.UNKNOWN
        )
    window = budget_state(
        summary.total_microusd,
        window_limit_microusd,
        lower_bound=summary.total_is_lower_bound,
    )
    return BudgetReport(
        per_run_limit_microusd=per_run_limit_microusd,
        window_limit_microusd=window_limit_microusd,
        per_run_states=states,
        per_run=per_run,
        window=window,
    )
