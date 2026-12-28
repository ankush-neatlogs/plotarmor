"""What the owner decides before the first run: the limits, and what production is compared on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from plotarmor.contract import ContractError
from plotarmor.schema.base import AtLeast, Positive, Record

MAX_VALID_DAYS = 365
DAY_MS = 24 * 60 * 60 * 1000


@dataclass(frozen=True, slots=True)
class Comparable(Record):
    """A behavior that production is held to. Its baseline is what the build check `measured_by`
    measured, and `lowest` and `highest` are how far production may be from it."""

    behavior: str
    measured_by: str
    lowest: float | None = None
    highest: float | None = None

    def validate(self) -> None:
        if self.lowest is None and self.highest is None:
            raise ContractError("lowest", "or highest is needed: without a limit nothing can drift")
        if None not in (self.lowest, self.highest) and self.lowest > self.highest:  # type: ignore[operator]
            raise ContractError("lowest", "cannot be above highest")


@dataclass(frozen=True, slots=True)
class Policy(Record):
    """An assessment keeps the whole policy as its `limits`.

    `limits` holds the limits under the names that the checks use, for the report. Runs that started
    before `set_at_ms` prove nothing against these limits.
    """

    set_at_ms: int
    limits: dict[str, Any]
    repeats: Annotated[int, AtLeast(2)]
    comparable: tuple[Comparable, ...] = ()
    valid_days: Positive = 90
    schema_version: Literal["plotarmor.policy/v1"] = "plotarmor.policy/v1"

    def validate(self) -> None:
        if self.valid_days > MAX_VALID_DAYS:
            raise ContractError("valid_days", f"must be at most {MAX_VALID_DAYS}")
        names = [item.behavior for item in self.comparable]
        if len(set(names)) != len(names):
            raise ContractError("comparable", "names a behavior twice")
        for name, limit in self.limits.items():
            if "duplicate" in name and limit != 0:
                raise ContractError(f"limits.{name}", "must be 0: no write may happen twice")
