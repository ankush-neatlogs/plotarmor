#!/usr/bin/env python3
"""Check GitHub workflows against the repository security rules."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ACTION_REF = re.compile(r"@[0-9a-f]{40}$")
USES = re.compile(r"^\s+uses:\s*(\S+)\s*$", re.MULTILINE)


def check_workflow(path: Path, text: str) -> list[str]:
    findings: list[str] = []
    if re.search(r"(?m)^\s*pull_request_target\s*:", text):
        findings.append(f"{path}: pull_request_target is not allowed")
    if re.search(r"\bsecrets\.", text):
        findings.append(f"{path}: secrets are not allowed")
    if re.search(r"(?m)^\s*(?:[^#\n]*: )?write(?:\s|$)", text) or "permissions: write-all" in text:
        findings.append(f"{path}: workflow permissions are not read-only")
    if not re.search(r"(?m)^permissions:\n(?:^  [^\n]+\n)*^  contents:\s*read\s*$", text):
        findings.append(f"{path}: permissions must grant contents: read")
    for action in USES.findall(text):
        if "@" not in action or not ACTION_REF.search(action):
            findings.append(f"{path}: action is not pinned by commit SHA: {action}")
    return findings


def check(root: Path) -> list[str]:
    workflow_root = root / ".github" / "workflows"
    paths = sorted((*workflow_root.glob("*.yml"), *workflow_root.glob("*.yaml")))
    if not paths:
        return [f"{workflow_root}: no workflow files found"]
    findings: list[str] = []
    for path in paths:
        findings.extend(check_workflow(path.relative_to(root), path.read_text(encoding="utf-8")))
    return findings


def main() -> int:
    findings = check(Path.cwd())
    if findings:
        print("workflow rules failed:", file=sys.stderr)
        print("\n".join(findings), file=sys.stderr)
        return 1
    print("workflow rules passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
