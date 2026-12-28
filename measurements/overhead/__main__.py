"""Run the overhead measurements and store the JSON result.

Use `.venv/bin/python -m measurements.overhead`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import budget_table, measure_all

DEFAULT_OUTPUT = Path(__file__).resolve().parent / "results.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure PlotArmor overhead in time and memory.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Where to write the JSON result.",
    )
    args = parser.parse_args(argv)
    result = measure_all()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.output}")
    print(f"load average: {result['meta']['load_average']}")
    print(f"duration: {result['meta']['duration_seconds']:.1f} s")
    print(budget_table(result["budget"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
