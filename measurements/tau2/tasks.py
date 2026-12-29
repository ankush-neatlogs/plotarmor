"""Which tasks are run, fixed before the first run (BENCH-091).

The rule: every task of retail and airline at the pinned commit
- whose expected actions hold at least one write, because a task without one gives guard nothing to do, and
- whose result the benchmark decides from the final database alone. A task that also needs a model as
  judge (`nl_assertions` or `communicate_info` in its reward) is left out: the judge would be one more
  model, and its default is one that this project may not call.

All such tasks are taken, so nothing is picked. Each list is in a seeded order: if less can be run, the
same share is taken from the front of each list (`--chosen 0.5`).

    python measurements/tau2/run.py --repo CHECKOUT --tasks     # checks the lists and says what they can show
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any

from measurements.tau2 import declarations
from plotarmor.stats import independent_values_for_mean_precision

COMMIT = "9daa383b5fe51615248e320759c86a9e100ba5fa"
SEED = 20261228
JUDGED = {"NL_ASSERTION": "nl_assertions", "COMMUNICATE": "communicate_info"}

CHOSEN: dict[str, tuple[str, ...]] = {
    "retail": tuple(
        """
        53 74 41 83 72 97 80 69 31 101 58 9 49 33 94 66 11 8 87 34 55 0 85 78 51 14 35 48 93 27
        84 91 96 64 100 81 23 75 88 42 52 61 102 7 26 92 82 5 90 1 22 112 20 15 56 30 99 79 18
        77 98 6 71 17 73 86 32 13
        """.split()
    ),
    "airline": tuple(
        """
        12 39 15 29 19 40 30 21 44 35 37 32 25 33 42 8 22 24 16 20 17
        """.split()
    ),
}

# How often two runs of one task by one agent end differently, as 2p(1-p) of the task. In the published
# runs of four agents on these tasks it is 0.15 to 0.27 (four runs each, corrected for that small number).
DISAGREEMENT = 0.2


def front(domain: str, share: float = 1.0) -> tuple[str, ...]:
    """This share of the committed tasks of a domain, from the front of its list."""
    if not 0 < share <= 1:
        raise SystemExit("tau2: --chosen takes a share above 0 and up to 1")
    names = CHOSEN[domain]
    return names[: math.ceil(share * len(names))]


def choose(repo: Path) -> dict[str, tuple[str, ...]]:
    """The lists by the rule above, from the tasks of the checkout."""
    chosen = {}
    for name, domain in declarations.DOMAINS.items():
        writes = {write.tool for write in domain.writes if write.identity or write.repeatable}
        tasks = json.loads((repo / "data/tau2/domains" / name / "tasks.json").read_text(encoding="utf-8"))
        ids = [task["id"] for task in tasks if _writes(task, writes) and not _judged(task)]
        random.Random(f"{SEED}:{name}").shuffle(ids)
        chosen[name] = tuple(ids)
    return chosen


def _writes(task: dict[str, Any], writes: set[str]) -> bool:
    return any(action["name"] in writes for action in task["evaluation_criteria"]["actions"] or ())


def _judged(task: dict[str, Any]) -> bool:
    criteria = task["evaluation_criteria"]
    return any(criteria.get(JUDGED[basis]) for basis in criteria["reward_basis"] if basis in JUDGED)


def can_exclude(tasks: int, runs: int, disagreement: float = DISAGREEMENT) -> float:
    """The half-width of the 95% interval for the loss in success, as a share: a loss above it would be
    seen. Each task is run `runs` times without and `runs` times with guard, and the task is the unit.

    If guard changes nothing, the two means of a task still differ by chance, with this spread.
    """
    spread = math.sqrt(disagreement / runs)
    low, high = 0.0, 1.0
    while high - low > 1e-4:
        middle = (low + high) / 2
        if independent_values_for_mean_precision(spread, middle) <= tasks:
            high = middle
        else:
            low = middle
    return high


def report(repo: Path) -> str:
    found = choose(repo)
    if found != CHOSEN:
        raise SystemExit(f"tau2: the tasks of {repo} give other lists than the committed ones: {found}")
    tasks = sum(len(ids) for ids in CHOSEN.values())
    lines = [f"{name}: {len(ids)} tasks: {' '.join(ids)}" for name, ids in CHOSEN.items()]
    lines.append(f"{tasks} tasks. With no difference found, the 95% interval for the loss in success reaches:")
    for runs in (1, 2, 4, 8):
        low, high = (can_exclude(tasks, runs, d) for d in (0.15, 0.27))
        lines.append(f"  {runs} runs each way: {100 * can_exclude(tasks, runs):.1f} points ({100 * low:.1f} to {100 * high:.1f})")
    for runs in (1, 4):
        needed = independent_values_for_mean_precision(math.sqrt(DISAGREEMENT / runs), 0.02)
        lines.append(f"  to exclude a loss of 2 points with {runs} runs each way: {needed} tasks")
    return "\n".join(lines)
