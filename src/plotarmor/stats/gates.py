"""Gates on one end of an interval, and the adjustment of p-values in a family of measures."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from ._base import NotEnoughData, _number
from .comparison import Comparison, Interval


class Direction(str, Enum):
    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"


class Verdict(str, Enum):
    MET = "met"
    NOT_MET = "not met"
    CANNOT_TELL = "cannot tell"


@dataclass(frozen=True, slots=True)
class GateResult:
    """The answer of one gate. It is true only when the gate is met."""

    verdict: Verdict
    direction: Direction
    margin: float
    must_improve: bool
    limit: float | None
    reason: str
    refusal: NotEnoughData | None = None

    def __bool__(self) -> bool:
        return self.verdict is Verdict.MET


@dataclass(frozen=True, slots=True)
class HolmAdjustment:
    """Adjusted p-values with the method and the family they were adjusted in, for the report."""

    family: tuple[str, ...]
    adjusted: Mapping[str, float]
    method: str = "Holm step-down"


def gate(
    result: Comparison | Interval | NotEnoughData,
    margin: float,
    direction: Direction | str,
    *,
    must_improve: bool = False,
) -> GateResult:
    """Decide one gate from one end of an interval: "met", "not met" or "cannot tell".

    `margin` is how much worse than no change the candidate may be, in the unit of the
    interval: 0.02 is 2 points for a difference of rates and 2% for a ratio. The gate is met
    when every value in the interval is within the margin, not met when none is, and cannot
    tell otherwise, or when the comparison was refused. With `must_improve` the margin is zero
    and no change does not meet the gate.
    """

    try:
        direction = Direction(direction)
    except ValueError:
        raise ValueError('direction must be "higher_is_better" or "lower_is_better"') from None
    margin = _number(margin, "margin")
    if margin < 0:
        raise ValueError("margin must not be negative: it is how much worse the candidate may be")
    if must_improve and margin != 0:
        raise ValueError("with must_improve the margin must be 0")
    if isinstance(result, NotEnoughData):
        reason = f"Not assessed: {result.detail}"
        return GateResult(Verdict.CANNOT_TELL, direction, margin, must_improve, None, reason, result)
    interval = result.interval if isinstance(result, Comparison) else result
    if not isinstance(interval, Interval):
        raise TypeError("result must be a Comparison, an Interval or a NotEnoughData")
    higher = direction is Direction.HIGHER_IS_BETTER
    limit = interval.no_change - margin if higher else interval.no_change + margin
    # Seen from the limit: good is the distance of the interval's worse end on the good side, bad that of its better end.
    good = interval.lower - limit if higher else limit - interval.upper
    bad = limit - interval.upper if higher else interval.lower - limit
    shown = f"{interval.confidence:.0%} interval {interval.lower:.4g} to {interval.upper:.4g}"
    need = ("above" if higher else "below") if must_improve else ("at least" if higher else "at most")
    if good > 0 or (good == 0 and not must_improve):
        verdict, reason = Verdict.MET, f"The whole {shown} is {need} {limit:.4g}."
    elif bad > 0 or (bad == 0 and must_improve):
        verdict, reason = Verdict.NOT_MET, f"No value in the {shown} is {need} {limit:.4g}."
    else:
        verdict = Verdict.CANNOT_TELL
        reason = f"The {shown} is partly {need} {limit:.4g} and partly not. More scenarios would narrow it."
    return GateResult(verdict, direction, margin, must_improve, limit, reason)


def holm_adjust(p_values: Mapping[str, float]) -> HolmAdjustment:
    """Adjust the p-values of one family of measures with Holm's step-down method.

    Give every measure that was tested, under the name it has in the report. A refused measure
    has no p-value and is not in the family.
    """

    values = {name: _number(value, f"p-value of {name}") for name, value in p_values.items()}
    if any(not 0 <= value <= 1 for value in values.values()):
        raise ValueError("a p-value must be between 0 and 1")
    adjusted: dict[str, float] = {}
    running = 0.0
    ordered = sorted(values, key=lambda name: values[name])
    for rank, name in enumerate(ordered):
        running = max(running, (len(ordered) - rank) * values[name])
        adjusted[name] = min(1.0, running)
    return HolmAdjustment(tuple(values), {name: adjusted[name] for name in values})
