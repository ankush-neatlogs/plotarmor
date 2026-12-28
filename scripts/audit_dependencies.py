#!/usr/bin/env python3
"""Audit the locked development dependencies without auditing the local package."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    exported = subprocess.run(
        [
            "uv",
            "export",
            "--locked",
            "--only-group",
            "dev",
            "--no-emit-project",
            "--format",
            "requirements.txt",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if exported.returncode:
        print(exported.stderr, file=sys.stderr, end="")
        return exported.returncode
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as requirements:
        requirements.write(exported.stdout)
        path = Path(requirements.name)
    try:
        audited = subprocess.run(
            ["pip-audit", "--strict", "--requirement", str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
        print(audited.stdout, end="")
        print(audited.stderr, file=sys.stderr, end="")
        return audited.returncode
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
