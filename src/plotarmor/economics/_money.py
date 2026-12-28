"""Whole microusd checks for the economics results."""

from __future__ import annotations

from typing import Any

from plotarmor.contract import MAX_INT, ContractError


def whole_money(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_INT:
        raise ContractError(where, f"must be a whole number of microusd from 0 to {MAX_INT}")
    return value


def optional_money(value: Any, where: str) -> int | None:
    if value is None:
        return None
    return whole_money(value, where)
