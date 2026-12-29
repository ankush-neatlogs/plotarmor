"""Check broad scenario folders without model calls.

Usage:
    python -m measurements.broad check FOLDER...
    python -m measurements.broad hash FOLDER
    python -m measurements.broad report RUN...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .checker import check_folders
from .hashing import folder_hash
from .report import analyze_runs, markdown


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("folders", nargs="+", type=Path)
    hashed = commands.add_parser("hash")
    hashed.add_argument("folder", type=Path)
    report = commands.add_parser("report")
    report.add_argument("runs", nargs="+", type=Path)
    report.add_argument("--json", action="store_true")
    report.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    if args.command == "hash":
        print(folder_hash(args.folder))
        return 0
    if args.command == "check":
        return 0 if check_folders(args.folders) else 1
    result = analyze_runs(args.runs)
    text = json.dumps(result, indent=2, sort_keys=True) + "\n" if args.json else markdown(result)
    if args.out:
        args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
