"""Export benchmark messages without verdict context, then join blind reader answers."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .core import export_run, join_readers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("run", type=Path)
    export.add_argument("--out", required=True, type=Path)
    export.add_argument("--sample", choices=("all", "unread"), default="unread")
    join = commands.add_parser("join")
    join.add_argument("run", type=Path)
    join.add_argument("--key", required=True, type=Path)
    join.add_argument("--reader", required=True, action="append", type=Path)
    join.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            count = export_run(args.run, args.out, args.sample)
            print(f"Exported {count} blind entries.")
            return 0
        found = join_readers(args.run, args.key, args.reader, args.out)
        print(f"Joined {found['entries']} entries. Agreement: {found['agreement']}.")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"blind: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
