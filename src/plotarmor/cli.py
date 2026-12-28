"""Command line entry point. MVP-005 owns this file."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from plotarmor import __version__


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="plotarmor")
    parser.add_argument("--version", action="version", version=f"plotarmor {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 2
