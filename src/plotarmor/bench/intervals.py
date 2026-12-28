"""The one door to statistics. The benchmark asks for an interval here and nowhere else.

Until `plotarmor.stats` is on main, no method is set. Then every rate is shown as a count with its
number of trials, no interval is shown, and every gate that needs one cannot tell. A rate from one
trial is never shown, with or without a method.

The method that was decided for the comparisons: the scenario is the unit. For each scenario, average
over its agents and repeats, take the difference between two subjects, and put a Student t interval
over these values, one for each scenario.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class Method(Protocol):
    name: str

    def rate(self, count: int, of: int) -> tuple[float, float] | None:
        """The 95% interval of a share, as (low, high) between 0 and 1. None if it cannot tell."""

    def difference(self, by_scenario: Sequence[float]) -> tuple[float, float] | None:
        """The 95% interval of the mean of one value for each scenario. None if it cannot tell."""


_method: Method | None = None


def use(method: Method | None) -> None:
    global _method
    _method = method


def method() -> Method | None:
    return _method


WHY_NONE = "no interval: the statistics module is not on main yet"
