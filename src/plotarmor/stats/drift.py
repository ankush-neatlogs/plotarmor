"""Drift: do repeats of one agent on one scenario, from the same state and with the same seed, take
the same path, cost the same and take as long?

Nothing here says how much drift is too much. It counts and measures, and it refuses to measure
from fewer repeats than the scenario asks for.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from ._base import NotEnoughData, RefusalReason
from .rates import SpreadSummary, summarize_repeats

# A stability scenario repeats 5 to 10 times. Fewer repeats show no drift, they only fail to show it.
MINIMUM_REPEATS = 5


@dataclass(frozen=True, slots=True)
class PathDrift:
    """How often two repeats took different paths. `share` is `pairs_that_differ / pairs`."""

    repeats: int
    distinct: int
    pairs: int
    pairs_that_differ: int
    share: float
    most_common: tuple[str, ...]
    most_common_count: int


@dataclass(frozen=True, slots=True)
class Drift:
    """`cost` and `latency` are the least, the middle and the greatest value of the repeats, and
    `relative_spread` is greatest minus least as a share of the middle one."""

    repeats: int
    path: PathDrift | NotEnoughData
    cost: SpreadSummary | NotEnoughData
    latency: SpreadSummary | NotEnoughData


def path_drift(paths: Sequence[Sequence[str]], *, minimum: int = MINIMUM_REPEATS) -> PathDrift | NotEnoughData:
    """Compare the paths of the repeats, each a list of steps in the order in which they were taken."""
    found = [tuple(path) for path in paths]
    refused = _too_few(len(found), minimum, "paths")
    if refused is not None:
        return refused
    counted = Counter(found)
    pairs = len(found) * (len(found) - 1) // 2
    same = 0
    for count in counted.values():
        same += count * (count - 1) // 2
    # Of the most frequent paths, the first one taken: the result does not depend on how ties sort.
    most = max(counted.values())
    common = next(path for path in found if counted[path] == most)
    return PathDrift(len(found), len(counted), pairs, pairs - same, (pairs - same) / pairs, common, most)


def drift(
    paths: Sequence[Sequence[str]],
    costs: Sequence[float | None],
    times: Sequence[float | None],
    *,
    minimum: int = MINIMUM_REPEATS,
) -> Drift:
    """Drift in path, cost and time over the repeats. A cost or a time that is unknown for one
    repeat leaves that measure out and the others in."""
    if not len(paths) == len(costs) == len(times):
        raise ValueError("Give one path, one cost and one time for each repeat.")
    return Drift(len(paths), path_drift(paths, minimum=minimum), _spread(costs, minimum, "cost"), _spread(times, minimum, "time"))


def _spread(values: Sequence[float | None], minimum: int, name: str) -> SpreadSummary | NotEnoughData:
    known = [value for value in values if value is not None]
    if len(known) < len(values):
        detail = f"The {name} of {len(values) - len(known)} of {len(values)} repeats is unknown, so its drift is not measured."
        return NotEnoughData(RefusalReason.UNKNOWN_VALUES, detail, None, len(known))
    refused = _too_few(len(known), minimum, f"{name}s")  # a refusal is false, so `or` would lose it
    return summarize_repeats(known, lower=0.0, upper=1.0) if refused is None else refused


def _too_few(found: int, minimum: int, what: str) -> NotEnoughData | None:
    if minimum < 2:
        raise ValueError("minimum must be at least 2")
    if found >= minimum:
        return None
    reason = RefusalReason.NO_RUNS if found == 0 else RefusalReason.ONE_RUN if found == 1 else RefusalReason.TOO_FEW_RUNS
    return NotEnoughData(reason, f"Drift needs {minimum} repeats, and there are {found} {what}.", minimum - found, found)
