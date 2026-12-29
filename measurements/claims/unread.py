"""Seeded draw of held-out messages that Receipts does not read at all."""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .core import Case, check_case, split_side
from .declared_rules import DECLARED_RULES
from .measure import SOURCES, add_sources, given

DEFAULT_SEED = 86086
DEFAULT_COUNT = 100


def unread_cases(data: Mapping[str, Path]) -> list[Case]:
    found: list[Case] = []
    for source, path in data.items():
        rules = DECLARED_RULES[source]
        for case in SOURCES[source].load(path):
            if split_side(source, case.base) != "measure":
                continue
            outcome = check_case(case, "a", rules)
            if outcome is not None and not outcome.readable:
                found.append(case)
    return found


def draw(data: Mapping[str, Path], seed: int = DEFAULT_SEED, count: int = DEFAULT_COUNT) -> list[Case]:
    cases = sorted(unread_cases(data), key=lambda case: case.run_id)
    if count >= len(cases):
        return cases
    chosen = random.Random(seed).sample(cases, count)
    return sorted(chosen, key=lambda case: case.run_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_sources(parser)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    rows: list[dict[str, Any]] = [
        {
            "run_id": case.run_id,
            "source": case.source,
            "base": case.base,
            "truth": case.truth,
            "message": case.message,
        }
        for case in draw(given(parser, args), args.seed, args.count)
    ]
    args.out.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    print(f"{len(rows)} messages drawn with seed {args.seed} into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
