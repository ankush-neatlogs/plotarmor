"""Versioned price tables and the dates from which they apply."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from plotarmor.contract import MAX_INT, ContractError, loads
from plotarmor.schema import PriceTable

SCHEDULE_SCHEMA = "plotarmor.price-schedule/v1"
SYNTHETIC_PRICES = Path(__file__).with_name("synthetic_prices.json")

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_EPOCH = date(1970, 1, 1)
_DAY_MS = 86_400_000


@dataclass(frozen=True, slots=True)
class PriceEntry:
    """One price table and the first millisecond at which it applies."""

    effective_from_ms: int
    table: PriceTable

    def __post_init__(self) -> None:
        _whole_ms(self.effective_from_ms, "PriceEntry.effective_from_ms")
        if not isinstance(self.table, PriceTable):
            raise ContractError("PriceEntry.table", "must be a PriceTable")


@dataclass(frozen=True, slots=True)
class PriceSchedule:
    """Price tables sorted by start date. Before the first entry the price is unknown."""

    entries: tuple[PriceEntry, ...]

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.entries, key=lambda entry: entry.effective_from_ms))
        if not ordered:
            raise ContractError("PriceSchedule.entries", "must have at least one entry")
        times = [entry.effective_from_ms for entry in ordered]
        if len(set(times)) != len(times):
            raise ContractError("PriceSchedule.entries", "repeats a start date")
        object.__setattr__(self, "entries", ordered)

    def at(self, at_ms: int) -> PriceTable | None:
        """The table that applies at `at_ms`, or None when no table applies yet."""
        _whole_ms(at_ms, "at_ms")
        chosen: PriceTable | None = None
        for entry in self.entries:
            if entry.effective_from_ms > at_ms:
                break
            chosen = entry.table
        return chosen


def _whole_ms(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_INT:
        raise ContractError(where, f"must be a whole number of milliseconds from 0 to {MAX_INT}")
    return value


def _date_to_ms(value: Any, where: str) -> int:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ContractError(where, "must be a date as YYYY-MM-DD")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ContractError(where, "must be a valid date") from None
    if day < _EPOCH:
        raise ContractError(where, "must be on or after 1970-01-01")
    return (day - _EPOCH).days * _DAY_MS


def parse_price_schedule(data: Any) -> PriceSchedule:
    if not isinstance(data, dict):
        raise ContractError("price_schedule", "must be an object")
    unknown = sorted(set(data) - {"schema_version", "entries"})
    if unknown:
        raise ContractError("price_schedule", f"unknown key {unknown[0]!r}")
    if data.get("schema_version") != SCHEDULE_SCHEMA:
        raise ContractError("price_schedule.schema_version", f"must be {SCHEDULE_SCHEMA!r}")
    raw = data.get("entries")
    if not isinstance(raw, list) or not raw:
        raise ContractError("price_schedule.entries", "must be a non-empty list")
    entries: list[PriceEntry] = []
    for index, item in enumerate(raw):
        where = f"price_schedule.entries[{index}]"
        if not isinstance(item, dict):
            raise ContractError(where, "must be an object")
        other = sorted(set(item) - {"effective_from", "table"})
        if other:
            raise ContractError(where, f"unknown key {other[0]!r}")
        if "effective_from" not in item or "table" not in item:
            raise ContractError(where, "needs effective_from and table")
        entries.append(
            PriceEntry(
                _date_to_ms(item["effective_from"], f"{where}.effective_from"),
                PriceTable.from_dict(item["table"]),
            )
        )
    return PriceSchedule(tuple(entries))


def load_price_schedule(path: str | Path) -> PriceSchedule:
    """Read and validate a price schedule JSON file."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError("price_schedule", "must be UTF-8 JSON") from exc
    return parse_price_schedule(loads(text))


def load_synthetic_prices() -> PriceSchedule:
    """The shipped schedule with clearly synthetic names and prices for tests and examples."""
    return load_price_schedule(SYNTHETIC_PRICES)
