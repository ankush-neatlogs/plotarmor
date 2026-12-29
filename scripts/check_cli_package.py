#!/usr/bin/env python3
"""Install the local tree offline and check the plotarmor command outside the checkout."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def invoke(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, check=False, capture_output=True, text=True)


def main() -> int:
    uv = shutil.which("uv")
    if uv is None:
        print("uv is required for the isolated package check", file=sys.stderr)
        return 2
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("UV_CONFIG_FILE", None)
    env["UV_NO_CONFIG"] = "1"
    env["UV_OFFLINE"] = "1"
    with tempfile.TemporaryDirectory(prefix="plotarmor-cli-package-") as name:
        folder = Path(name)
        venv = folder / "venv"
        work = folder / "work"
        work.mkdir()
        for command in (
            [uv, "venv", "--offline", "--python", sys.executable, str(venv)],
            [uv, "pip", "install", "--offline", "--no-deps", "--python", str(venv / "bin" / "python"), str(ROOT)],
        ):
            done = invoke(command, work, env)
            if done.returncode != 0:
                print(done.stdout + done.stderr, file=sys.stderr, end="")
                return 1
        script = venv / "bin" / "plotarmor"
        python = venv / "bin" / "python"
        if not script.is_file():
            print(f"the installed package has no plotarmor command at {script}", file=sys.stderr)
            return 1

        located = invoke([str(python), "-c", "import plotarmor; print(plotarmor.__file__)"], work, env)
        if located.returncode != 0:
            print(located.stdout + located.stderr, file=sys.stderr, end="")
            return 1
        module_file = Path(located.stdout.strip()).resolve()
        if ROOT in module_file.parents:
            print(f"installed package resolves into the checkout: {module_file}", file=sys.stderr)
            return 1

        version = invoke(
            [str(python), "-c", "from importlib.metadata import version; print(version('plotarmor'))"],
            work,
            env,
        )
        if version.returncode != 0:
            print(version.stdout + version.stderr, file=sys.stderr, end="")
            return 1
        expected_version = version.stdout.strip()
        shown = invoke([str(script), "--version"], work, env)
        if shown.returncode != 0 or shown.stderr or shown.stdout != f"plotarmor {expected_version}\n":
            print(f"version check failed: {shown.stdout!r} {shown.stderr!r}", file=sys.stderr)
            return 1

        helped = invoke([str(script), "--help"], work, env)
        if helped.returncode != 0 or helped.stderr or not helped.stdout.startswith("usage: plotarmor"):
            print(f"help check failed: {helped.stdout!r} {helped.stderr!r}", file=sys.stderr)
            return 1
        if not re.search(r"(?m)^\s+check\s", helped.stdout):
            print(f"help does not list the check command: {helped.stdout}", file=sys.stderr)
            return 1

        for sample, verdict, code in (
            ("refund-recovered", "PASS", 0),
            ("refund-duplicate", "BLOCK", 1),
        ):
            checked = invoke([str(script), "check", "--sample", sample], work, env)
            if checked.returncode != code or checked.stderr:
                print(f"sample {sample} failed: code={checked.returncode} stderr={checked.stderr!r}", file=sys.stderr)
                return 1
            try:
                result = json.loads(checked.stdout)
            except json.JSONDecodeError as exc:
                print(f"sample {sample} did not print JSON: {exc}", file=sys.stderr)
                return 1
            if result.get("verdict") != verdict:
                print(f"sample {sample} gave {result.get('verdict')!r}, wanted {verdict!r}", file=sys.stderr)
                return 1

    print(f"ok: plotarmor {expected_version} from {module_file}")
    print("ok: --version, --help and synthetic samples run outside the checkout")
    return 0


if __name__ == "__main__":
    sys.exit(main())
