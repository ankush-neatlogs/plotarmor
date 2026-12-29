"""Which code runs: the benchmark of others, unchanged, and PlotArmor, named by what is on the disk."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# What decides in a run with PlotArmor. A commit alone does not say whether two runs had the same Shield.
PRODUCT = ("src/plotarmor/shield", "src/plotarmor/runtime", "src/plotarmor")
NO_CACHES = ("PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE")  # set by read_no_caches, for child processes too


def unchanged(repo: Path, commit: str, name: str, made: Sequence[str] = ()) -> None:
    """Stop unless the checkout is the pinned commit and holds nothing else. An extra module could be imported
    by the benchmark, also one that git ignores. Only the caches of Python and pytest may be there, and the
    folders in `made`, which the caller has to check itself."""

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout

    try:
        head = git("rev-parse", "HEAD").strip()
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit(f"{name}: {repo} is no checkout of the benchmark") from None
    if head != commit:
        raise SystemExit(f"{name}: {repo} is not the unchanged commit {commit[:7]}")
    found = git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignored").split("\0")
    if changes := [line for line in found if line and not _may_be_there(line, made)]:
        raise SystemExit(
            f"{name}: {repo} is not the unchanged commit {commit[:7]}. Changed or added: "
            + ", ".join(line[3:] for line in changes[:5])
        )


def _may_be_there(line: str, made: Sequence[str]) -> bool:
    state, path = line[:2], Path(line[3:])
    compiled = path.parent.name == "__pycache__" and path.suffix == ".pyc"
    return state in ("!!", "??") and (compiled or path.parts[0] in (".pytest_cache", *made))


def read_no_caches() -> None:
    """For this process and those that it starts, until they end: Python takes no compiled file from beside a
    source, because git cannot say if the two fit. It looks in an empty folder, and writes nothing there."""
    empty = tempfile.mkdtemp(prefix="no-compiled-files-")
    atexit.register(shutil.rmtree, empty, ignore_errors=True)
    sys.pycache_prefix = os.environ["PYTHONPYCACHEPREFIX"] = empty
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


def product(root: Path, name: str) -> dict[str, Any]:
    """Which PlotArmor runs: the commit, and the git tree of each part as it is on the disk now, with every
    change that is not committed. `git rev-parse COMMIT:src/plotarmor/shield` gives the same for a commit."""
    import plotarmor

    # Something may have imported PlotArmor before, and PYTHONPATH may lead it to another checkout.
    if (loaded := Path(plotarmor.__file__).resolve().parent) != root / "src" / "plotarmor":
        raise SystemExit(f"{name}: PlotArmor comes from {loaded}, not from {root}. Set PYTHONPATH to {root / 'src'}")

    def git(*args: str, **env: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=True, env={**os.environ, **env}
        )
        return done.stdout.strip()

    with tempfile.TemporaryDirectory() as folder:  # an index of our own, so that nothing gets staged
        index = {"GIT_INDEX_FILE": str(Path(folder, "index"))}
        git("read-tree", "HEAD", **index)
        git("add", "--all", "--", PRODUCT[-1], **index)
        now = git("write-tree", **index)
    trees = {part: git("rev-parse", f"{now}:{part}") for part in PRODUCT}
    return {"commit": git("rev-parse", "HEAD") + ("+changes" if git("status", "--porcelain") else ""), "trees": trees}
