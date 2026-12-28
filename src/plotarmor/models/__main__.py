"""Accept a recording that you edited on purpose, so that it can be replayed again."""

from __future__ import annotations

import argparse
import sys

from .recording import accept_edit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m plotarmor.models", description=__doc__)
    parser.add_argument("command", choices=["accept"])
    parser.add_argument("file", help="the recording")
    args = parser.parse_args(argv)
    try:
        turns = accept_edit(args.file)
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"{args.file} is accepted with {turns} turns, and marked as edited.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
