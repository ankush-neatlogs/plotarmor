"""The price tables of an owner, each with the date from which it applies."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.contract import ContractError, loads
from plotarmor.schema import PriceTable, price_at

SCHEDULE_SCHEMA = "plotarmor.price-schedule/v1"
SYNTHETIC_PRICES = Path(__file__).with_name("synthetic_prices.json")


@dataclass(frozen=True, slots=True)
class PriceSchedule:
    """Price tables in the order of `applies_from`. Before the first one the price is unknown."""

    tables: tuple[PriceTable, ...]

    def __post_init__(self) -> None:
        if not self.tables or any(not isinstance(table, PriceTable) for table in self.tables):
            raise ContractError("PriceSchedule.tables", "must be a list of at least one PriceTable")
        ordered = tuple(sorted(self.tables, key=lambda table: table.applies_from))
        if len({table.applies_from for table in ordered}) != len(ordered):
            raise ContractError("PriceSchedule.tables", "repeats an applies_from")
        object.__setattr__(self, "tables", ordered)

    def at(self, at_ms: int | None) -> PriceTable | None:
        """The table that applies at `at_ms`, or None when none does yet or the time is unknown."""
        return price_at(self.tables, at_ms)


def parse_price_schedule(data: Any) -> PriceSchedule:
    if not isinstance(data, dict):
        raise ContractError("price_schedule", "must be an object")
    unknown = sorted(set(data) - {"schema_version", "tables"})
    if unknown:
        raise ContractError("price_schedule", f"unknown key {unknown[0]!r}")
    if data.get("schema_version") != SCHEDULE_SCHEMA:
        raise ContractError("price_schedule.schema_version", f"must be {SCHEDULE_SCHEMA!r}")
    raw = data.get("tables")
    if not isinstance(raw, list) or not raw:
        raise ContractError("price_schedule.tables", "must be a non-empty list")
    for index, item in enumerate(raw):
        if isinstance(item, dict) and "applies_from" not in item:
            raise ContractError(f"price_schedule.tables[{index}]", "needs applies_from")
    return PriceSchedule(tuple(PriceTable.from_dict(item) for item in raw))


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
