"""Check by simulation how often the intervals of this module hold the truth.

Benchmarks are invented whose true answer is known, each is put through the public functions,
and the share of intervals that hold the truth is counted. The numbers and what follows from
them are in docs/statistics.md.

    python -m plotarmor.stats.simulation            # the short study that the tests run
    python -m plotarmor.stats.simulation --table    # the table of the document, a minute or two
"""

from __future__ import annotations

import argparse
import math
import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from ._base import Measurement, NotEnoughData, _by_key, _group, _mean, _scenario_means, _student_t_quantile, _variance
from .comparison import Comparison, paired_difference, paired_disagreement_change, paired_ratio, paired_variance_change
from .rates import EventRate, event_rate

SEED = 20261228
# How much the runs of one scenario resemble each other when scenarios differ: the share of the variance between them.
ALIKE = 0.3


@dataclass(frozen=True, slots=True)
class Design:
    scenarios: int
    agents: int
    repeats: int
    # True: scenarios differ from each other, and all agents meet the same scenario. False: every run is alike.
    correlated: bool


@dataclass(frozen=True, slots=True)
class Row:
    """What one measure did in one kind of benchmark. Shares are of the benchmarks that got an interval."""

    case: str
    measure: str
    design: Design
    benchmarks: int
    refused: int
    covered: float | None
    # Only where the truth is no change: the share with a p-value below 0.05.
    false_alarms: float | None
    # Only for a rate: the share of benchmarks with a count of zero, and coverage if their trials were called independent.
    zero: float | None = None
    covered_if_independent: float | None = None
    # Only for a difference of rates: coverage of a plain t interval over the same scenarios, which is not used.
    covered_by_plain_t: float | None = None


CASES = ("success, no change", "success, better", "harm, no change", "harm, mostly stopped", "cost, no change", "cost, 3% more")


def study(case: str, design: Design, benchmarks: int, seed: int = SEED) -> list[Row]:
    """Invent `benchmarks` benchmarks of one case and design, and count what each measure did with them."""

    rng = random.Random(f"{seed}:{case}:{design}")
    tallies: dict[str, _Tally] = {}
    for _ in range(benchmarks):
        for measure, truth, result, plain in _benchmark(case, design, rng):
            tallies.setdefault(measure, _Tally()).add(truth, result, plain)
    no_change = "no change" in case
    return [tally.row(case, measure, design, benchmarks, no_change) for measure, tally in tallies.items()]


def short_study() -> list[Row]:
    """The benchmarks that the tests check: the size of the judged benchmark, the fewest scenarios, and one agent."""

    judged = Design(18, 3, 5, True)
    rows = [row for case in CASES for row in study(case, judged, 300)]
    rows += study("success, better", Design(6, 1, 3, True), 400)
    rows += study("cost, 3% more", Design(6, 1, 3, True), 400)
    rows += study("harm, mostly stopped", Design(18, 1, 5, False), 300)
    return rows


def table_study(benchmarks: int = 1000) -> list[Row]:
    """The benchmarks of the table in docs/statistics.md."""

    designs = [
        Design(scenarios, agents, repeats, correlated)
        for correlated in (True, False)
        for agents, repeats in ((1, 3), (2, 5), (3, 10))
        for scenarios in (6, 12, 18)
    ]
    return [row for case in CASES for design in designs for row in study(case, design, benchmarks)]


_Outcome = tuple[str, float, object, tuple[float, float] | None]


def _benchmark(case: str, design: Design, rng: random.Random) -> Iterator[_Outcome]:
    kind, _, effect = case.partition(", ")
    changed = effect != "no change"
    if kind == "cost":
        yield from _cost_benchmark(design, rng, math.log(1.03) if changed else 0.0)
        return
    mean = 0.7 if kind == "success" else 0.1
    # The candidate turns a third of the failures into successes, or stops four of five harms.
    share = 1 / 3 if kind == "success" else 0.8
    before: list[Measurement] = []
    after: list[Measurement] = []
    for scenario in range(design.scenarios):
        if not design.correlated:
            old = mean
            new = mean if not changed else (old + (1 - old) * share if kind == "success" else old * (1 - share))
        elif changed:
            old = _beta(rng, mean, ALIKE)
            part = _beta(rng, share, ALIKE)
            new = old + (1 - old) * part if kind == "success" else old * (1 - part)
        else:
            # Both sides are drawn alike around the scenario's own rate, so neither is better.
            centre = _beta(rng, mean, ALIKE)
            old = _beta(rng, centre, 0.1)
            new = _beta(rng, centre, 0.1)
        for agent in range(design.agents):
            for repeat in range(design.repeats):
                before.append(Measurement(f"s{scenario}", f"a{agent}", repeat, float(rng.random() < old)))
                after.append(Measurement(f"s{scenario}", f"a{agent}", repeat, float(rng.random() < new)))
    alike = ALIKE if design.correlated else 0.0
    if not changed:
        mean_after, differ_before, differ_after = mean, 0.0, 0.0
    elif kind == "success":
        # The candidate fails where the baseline fails and the change does not help: a product of two rates.
        mean_after = 1 - (1 - mean) * (1 - share)
        differ_before = _differ(1 - mean, _square(1 - mean, alike))
        differ_after = _differ(1 - mean_after, _square(1 - mean, alike) * _square(1 - share, alike))
    else:
        mean_after = mean * (1 - share)
        differ_before = _differ(mean, _square(mean, alike))
        differ_after = _differ(mean_after, _square(mean, alike) * _square(1 - share, alike))
    yield "difference of rates", mean_after - mean, paired_difference(before, after), _plain_t(before, after)
    if kind == "success":
        yield "change in disagreement", differ_after - differ_before, paired_disagreement_change(before, after), None
    else:
        yield "rate, baseline", mean, event_rate(before), None
        yield "rate, candidate", mean_after, event_rate(after), None


def _cost_benchmark(design: Design, rng: random.Random, log_ratio: float) -> Iterator[_Outcome]:
    before: list[Measurement] = []
    after: list[Measurement] = []
    for scenario in range(design.scenarios):
        # Some scenarios cost many times more than others, and the candidate's extra cost differs between them.
        size = rng.lognormvariate(0, 1.0) if design.correlated else 1.0
        extra = rng.gauss(0, 0.08) if design.correlated else 0.0
        for agent in range(design.agents):
            for repeat in range(design.repeats):
                # The extra cost is split over both sides, so that with no change neither side varies more.
                cost = size * math.exp(-extra / 2) * rng.lognormvariate(0, 0.5)
                before.append(Measurement(f"s{scenario}", f"a{agent}", repeat, cost))
                cost = size * math.exp(log_ratio + extra / 2) * rng.lognormvariate(0, 0.5)
                after.append(Measurement(f"s{scenario}", f"a{agent}", repeat, cost))
    yield "ratio", math.exp(log_ratio), paired_ratio(before, after), None
    if log_ratio == 0:
        yield "change in variance", 0.0, paired_variance_change(before, after), None


def _plain_t(before: Sequence[Measurement], after: Sequence[Measurement]) -> tuple[float, float]:
    """Return the plain 95% t interval of the difference over scenarios, to show what the correction is for."""

    old = _scenario_means(_group(_by_key(before, "baseline")))
    new = _scenario_means(_group(_by_key(after, "candidate")))
    values = [value - start for start, value in zip(old, new, strict=True)]
    half_width = _student_t_quantile(0.975, len(values) - 1) * math.sqrt(_variance(values) / len(values))
    return _mean(values) - half_width, _mean(values) + half_width


def _beta(rng: random.Random, mean: float, alike: float) -> float:
    """Draw a rate with this mean, whose variance is the share `alike` of the largest that the mean allows."""

    mean = min(max(mean, 1e-9), 1 - 1e-9)
    weight = (1 - alike) / alike
    return rng.betavariate(mean * weight, (1 - mean) * weight)


def _square(mean: float, alike: float) -> float:
    """Return the mean of the square of a rate that `_beta` draws."""

    return mean * mean + alike * mean * (1 - mean)


def _differ(mean: float, mean_square: float) -> float:
    """Return the chance that two runs with the same rate end differently, over the rates of all scenarios."""

    return 2 * (mean - mean_square)


class _Tally:
    def __init__(self) -> None:
        self.refused = self.given = self.covered = self.alarms = self.zero = self.covered_if_independent = 0
        self.plain = 0
        self.rate = self.has_plain = False

    def add(self, truth: float, result: object, plain: tuple[float, float] | None) -> None:
        if isinstance(result, NotEnoughData):
            self.refused += 1
            return
        self.given += 1
        if isinstance(result, Comparison):
            self.covered += result.interval.lower <= truth <= result.interval.upper
            self.alarms += result.p_value < 0.05
            if plain is not None:
                self.has_plain = True
                self.plain += plain[0] <= truth <= plain[1]
            return
        assert isinstance(result, EventRate)
        self.rate = True
        covered = result.lower <= truth <= result.upper
        self.covered += covered
        if result.bound_if_independent is None:
            self.covered_if_independent += covered
        else:
            self.zero += 1
            self.covered_if_independent += truth <= result.bound_if_independent

    def row(self, case: str, measure: str, design: Design, benchmarks: int, no_change: bool) -> Row:
        given = self.given
        return Row(
            case,
            measure,
            design,
            benchmarks,
            self.refused,
            self.covered / given if given else None,
            self.alarms / given if given and no_change and not self.rate else None,
            self.zero / given if given and self.rate else None,
            self.covered_if_independent / given if given and self.rate else None,
            self.plain / given if given and self.has_plain else None,
        )


def _share(value: float | None) -> str:
    return "" if value is None else f"{value:.0%}"


def markdown(rows: Sequence[Row]) -> str:
    """Lay the rows out as the table of docs/statistics.md: one line for each case, measure and kind of design."""

    lines = [
        "| Case | Measure | Scenarios differ | Agents x repeats | Coverage at 6, 12, 18 scenarios | Plain t interval "
        "| False alarms | Refused |",
        "|---|---|---|---|---|---|---|---|",
    ]
    groups: dict[tuple[str, str, bool, int, int], list[Row]] = {}
    for row in rows:
        design = row.design
        groups.setdefault((row.case, row.measure, design.correlated, design.agents, design.repeats), []).append(row)
    for (case, measure, correlated, agents, repeats), group in groups.items():
        group.sort(key=lambda row: row.design.scenarios)
        covered = ", ".join(_share(row.covered) or "none" for row in group)
        if group[0].zero is not None:
            covered += " (" + ", ".join(_share(row.covered_if_independent) for row in group) + ")"
        plain = ", ".join(_share(row.covered_by_plain_t) for row in group) if group[0].covered_by_plain_t is not None else ""
        alarms = ", ".join(_share(row.false_alarms) for row in group) if group[0].false_alarms is not None else ""
        refused = ", ".join(_share(row.refused / row.benchmarks) for row in group)
        lines.append(
            f"| {case} | {measure} | {'yes' if correlated else 'no'} | {agents} x {repeats} | {covered} | {plain} "
            f"| {alarms} | {refused} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--table", action="store_true", help="run the long study of docs/statistics.md")
    parser.add_argument("--benchmarks", type=int, default=1000, help="benchmarks for each line of the long study")
    arguments = parser.parse_args()
    if arguments.table:
        print(markdown(table_study(arguments.benchmarks)))
        return
    for row in short_study():
        design = row.design
        print(
            f"{row.case:22} {row.measure:23} {design.scenarios:2} x {design.agents} x {design.repeats:2} "
            f"{'differ' if design.correlated else 'alike '}  covered {_share(row.covered):>4}  "
            f"plain t {_share(row.covered_by_plain_t):>4}  false alarms {_share(row.false_alarms):>3}  "
            f"refused {row.refused}/{row.benchmarks}"
        )


if __name__ == "__main__":
    main()
