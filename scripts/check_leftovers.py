#!/usr/bin/env python3
"""Fail if a check subprocess leaves children or listening sockets behind."""

from __future__ import annotations

import os
import subprocess
import sys


def command(args: list[str]) -> str:
    try:
        return subprocess.run(args, check=False, capture_output=True, text=True).stdout
    except OSError:
        return ""


def descendants(pid: str) -> set[str]:
    found: set[str] = set()
    pending = [pid]
    while pending:
        parent = pending.pop()
        children = command(["pgrep", "-P", parent]).split()
        for child in children:
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


def ancestors(pid: str) -> set[str]:
    found: set[str] = set()
    current = pid
    while current not in found:
        found.add(current)
        parent = command(["ps", "-o", "ppid=", "-p", current]).strip()
        if not parent or parent == current or parent == "1":
            break
        current = parent
    return found


def main() -> int:
    pid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not pid:
        print("leftover process and port check needs the check process id", file=sys.stderr)
        return 2
    ignored = ancestors(str(os.getpid()))
    children = descendants(pid) - ignored
    listeners: list[str] = []
    for child in sorted(children):
        output = command(["lsof", "-nP", "-a", "-p", child, "-iTCP", "-sTCP:LISTEN"]).strip()
        if output:
            listeners.append(output)
    if children or listeners:
        if children:
            print(f"leftover child processes for {pid}: {' '.join(sorted(children))}", file=sys.stderr)
        if listeners:
            print("\n".join(listeners), file=sys.stderr)
        return 1
    print("leftover process and port check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
