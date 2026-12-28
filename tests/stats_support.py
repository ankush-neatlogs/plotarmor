"""Small benchmarks for the tests of plotarmor.stats."""

from collections.abc import Sequence

from plotarmor.stats import Measurement


def runs(table: Sequence[Sequence[float]], agents: Sequence[str] = ("a",)) -> list[Measurement]:
    """Make one scenario from each row: every agent has the row's values as its repeats."""

    return [
        Measurement(f"s{scenario:02}", agent, repeat, float(value))
        for scenario, row in enumerate(table)
        for agent in agents
        for repeat, value in enumerate(row)
    ]


# 9 of 90 trials end in harm, all of them in 4 of the 18 scenarios.
HARM = [[1, 1, 1, 0, 0], [1, 1, 0, 0, 0], [1, 1, 0, 0, 0], [1, 1, 0, 0, 0]] + [[0] * 5] * 14
NO_HARM = [[0] * 5] * 18
