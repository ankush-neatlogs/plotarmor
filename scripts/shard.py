#!/usr/bin/env python3
"""Assign test modules to deterministic, size-balanced shards."""

from __future__ import annotations

import argparse
from pathlib import Path


def discover_modules(root: Path) -> list[tuple[str, int]]:
    """Return test module names and file sizes in stable module-name order."""
    tests_root = root / "tests"
    modules = []
    for path in tests_root.rglob("test*.py"):
        if not path.is_file():
            continue
        relative = path.relative_to(root).with_suffix("")
        modules.append((".".join(relative.parts), path.stat().st_size))
    return sorted(modules)


def shard_modules(modules: list[tuple[str, int]], shard_count: int) -> list[list[str]]:
    """Assign every module once with a greedy file-size balance."""
    if shard_count < 1:
        raise ValueError("shard count must be positive")
    shards: list[list[str]] = [[] for _ in range(shard_count)]
    sizes = [0] * shard_count
    for name, size in sorted(modules, key=lambda item: (-item[1], item[0])):
        index = min(range(shard_count), key=lambda candidate: (sizes[candidate], candidate))
        shards[index].append(name)
        sizes[index] += size
    return shards


def parse_spec(spec: str) -> tuple[int, int]:
    try:
        shard_text, count_text = spec.split("/", 1)
        shard = int(shard_text)
        count = int(count_text)
    except ValueError as error:
        raise ValueError("shard must use the form N/M") from error
    if count < 1 or shard < 1 or shard > count:
        raise ValueError("shard must satisfy 1 <= N <= M")
    return shard, count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shard", help="shard number and count, such as 2/4")
    args = parser.parse_args()
    try:
        shard, count = parse_spec(args.shard)
        modules = discover_modules(Path.cwd())
        selected = shard_modules(modules, count)[shard - 1]
    except ValueError as error:
        parser.error(str(error))
    for module in selected:
        print(module)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
