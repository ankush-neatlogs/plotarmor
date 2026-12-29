"""Check, run or report one half of the broad benchmark."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from measurements.benchmark import Refused, add_commands
from measurements.full_product import __main__ as runner

from .checker import check_folders
from .hashing import folder_hash
from .report import analyze_runs, markdown
from .run import MODELS, PLAN, start
from .scripted import run_scripted


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add_commands(commands, PLAN, MODELS, runner.SCENARIOS, broad=True)
    check = commands.add_parser("check")
    check.add_argument("folders", nargs="+", type=Path)
    hashed = commands.add_parser("hash")
    hashed.add_argument("folder", type=Path)
    scripted = commands.add_parser("scripted")
    scripted.add_argument("--half", required=True, choices=("open", "locked"))
    scripted.add_argument("--out", required=True, type=Path)
    scripted.add_argument("--scenarios", type=Path)
    scripted.add_argument("--compare", nargs="*", type=Path, default=[])
    report = commands.add_parser("report")
    report.add_argument("runs", nargs="+", type=Path)
    report.add_argument("--json", action="store_true")
    report.add_argument("--out", type=Path)
    report.add_argument("--truth", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "scripted":
            print(run_scripted(args.half, args.out, args.scenarios, args.compare), end="")
            return 0
        if args.command == "hash":
            print(folder_hash(args.folder))
            return 0
        if args.command == "check":
            return 0 if check_folders(args.folders) else 1
        if args.command in ("run", "rehearse"):
            return start(args)
        if args.command == "summary":
            found = runner.summarize(args.out, args.first_repeats, plan_path=args.plan)
            if "half" not in found:
                raise Refused("This is not a broad run.")
            print(runner._text(found))
            return 0 if found["rehearsal"] or found["pin"]["accepted"] else 2
        result = analyze_runs(args.runs, args.truth)
        text = json.dumps(result, indent=2, sort_keys=True) + "\n" if args.json else "".join(markdown(row) for row in result["models"])
        if args.out:
            args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(text, end="")
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError) as error:
        print(f"broad: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
