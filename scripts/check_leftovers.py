#!/usr/bin/env python3
"""Fail if a check subprocess leaves children or listening sockets behind."""

from __future__ import annotations

import subprocess
import sys


def command(args: list[str]) -> str:
    try:
        return subprocess.run(args, check=False, capture_output=True, text=True).stdout
    except OSError:
        return ""


def main() -> int:
    pid = sys.argv[1] if len(sys.argv) > 1 else ""
    children = command(["pgrep", "-P", pid]).strip() if pid else ""
    listeners = command(["lsof", "-nP", "-a", "-p", pid, "-iTCP", "-sTCP:LISTEN"]).strip() if pid else ""
    if children or listeners:
        if children:
            print(f"leftover child processes for {pid}: {children}", file=sys.stderr)
        if listeners:
            print(listeners, file=sys.stderr)
        return 1
    print("leftover process and port check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
